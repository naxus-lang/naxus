"""Validate standard UTF-8 readers before replacing any public entry point."""
import os
import re
import shutil

from instrument import instrument
from prefix import MODES, ROOT, run


def check(sdk, work):
    work.mkdir()
    packages = work / "packages"
    shutil.copytree(ROOT / "standard/text", packages / "@naxus/text")
    source = work / "main.nx"
    fixture = ROOT / "scripts/bootstrap/fixtures/text-readers"
    shutil.copyfile(fixture / "main.nx", source)
    shutil.copyfile(fixture / "chunk-checks.nx", packages / "@naxus/text/chunk-checks.nx")
    compiler = sdk / "bin/naxus-compiler"
    probe = work / "readers.ll"
    run(work, compiler, "compile", source, packages, probe)
    ir = probe.read_text()
    methods = re.findall(r'define internal \w+ @(String(?:Scalar|Search|Positions)\.[^(]+)\((.*?)(?=define |$)', ir, re.S)
    assert {method.split("$")[0] for method, _ in methods} == {
        "StringScalar.read", "StringScalar.previous", "StringSearch.equal", "StringSearch.ends",
        "StringSearch.matches", "StringSearch.index", "StringPositions.advance", "StringPositions.length", "StringPositions.seek",
        "StringPositions.point", "StringPositions.sliceSize",
    }
    names = {name for name, _ in methods}
    calls = {}
    for name, body in methods:
        callees = re.findall(r'call [^ ]+ @([^ (]+)\(', body)
        assert body.count("call ") == len(callees) and "invoke " not in body, name
        assert not set(callees) - names - {"nx_text_byte", "nx_text_size", "nx_text_word", "llvm.trap"}, (name, callees)
        assert "%cursor" not in body and "alloca ptr" not in body, name
        calls[name] = names.intersection(callees)
    while calls:
        leaves = {name for name, edges in calls.items() if not edges}
        assert leaves, calls
        calls = {name: edges - leaves for name, edges in calls.items() if name not in leaves}

    # A chunk owns its array. Any implicit parameter copies must be
    # accounted for separately from the pure read-only methods above.
    chunks = re.findall(r"define internal \w+ @StringSlice\.copy\$[^(]+\((.*?)(?=define |$)", ir, re.S)
    assert len(chunks) == 1
    callees = re.findall(r"call [^ ]+ @([^ (]+)\(", chunks[0])
    assert chunks[0].count("call ") == len(callees) and "invoke " not in chunks[0]
    assert not set(callees) - names - {
        "nx_text_byte", "nx_text_size", "llvm.trap", "llvm.memmove.p0.p0.i64", "llvm.memset.p0.i64",
        "naxus_string_dup", "naxus_string_free", "nx.text.replace",
    }, callees

    assert ir.count("define internal i32 @App.verify$.string.string(") == 1
    # Lowering sanitizers on a .ll input requires the attribute on the
    # actual loads, including the always-inline byte and word primitives.
    ir, count = re.subn(r"(define internal \w+ @(?:String|nx_text_)\w*[^{}]*?\))((?: alwaysinline)?) \{",
                        r"\1\2 sanitize_address {", ir)
    assert count >= len(names) + 3, count
    probe.write_text(ir + """
define i32 @verify_views(ptr %a, ptr %b) {
  %failed = alloca { i1, ptr, i64, i32, i1 }
  store { i1, ptr, i64, i32, i1 } zeroinitializer, ptr %failed
  %r = call i32 @App.verify$.string.string(ptr null, ptr %a, ptr %b, ptr %failed)
  %error = load i1, ptr %failed
  %status = select i1 %error, i32 -1, i32 %r
  ret i32 %status
}
""")
    instrument(probe)
    for mode, opt, _ in MODES:
        exe = work / mode
        run(ROOT, "/usr/bin/clang", "-Wno-override-module", opt, "-fsanitize=address,undefined",
            "-DNX_ALLOC_PROFILE", "-include", "scripts/track-alloc.h", "scripts/track-alloc.c",
            "scripts/bootstrap/text-readers.c", probe, sdk / "runtime/naxus_rt.c", "-o", exe)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        output = run(work, exe, env=env)
        assert output.endswith("remaining=0 live=0\n"), output
        print(mode, "private UTF-8 readers", output.strip())
        lifetime = work / (mode + "-lifetime")
        run(ROOT, "/usr/bin/clang", opt, "-fsanitize=address,undefined",
            "-DNX_ALLOC_PROFILE", "-include", "scripts/track-alloc.h", "scripts/track-alloc.c",
            "scripts/bootstrap/text-lifetime.c", sdk / "runtime/naxus_rt.c", "-o", lifetime)
        output = run(work, lifetime, env=env)
        assert output.endswith("remaining=0 live=0\n"), output
        print(mode, "text ownership", output.strip())
        failure = run(work, lifetime, env={**env, "NX_FAIL_AT": "1"})
        assert "allocations=0 bytes=0 peak=0 remaining=0 live=0" in failure, failure

    source.write_text("""import { nx_text_size } from '@naxus/text/text-ffi';
class App { run() { console.log(nx_text_size("x")); return 0.0; } }""")
    failure = run(work, compiler, "compile", source, packages, work / "denied.ll", status=1)
    assert "invalid native bindings" in failure and not (work / "denied.ll").exists(), failure
