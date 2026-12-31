"""Validate standard UTF-8 readers before replacing any public entry point."""
import os
import re

from fixtures_support import prepare_text_readers
from instrument import instrument
from prefix import MODES, ROOT, run


READERS = {
    "nx_view_count": ("StringPositions.countTail$.string.i64", "i64", 1, ""),
    "nx_view_index": ("StringPositions.resume$.string.i64.i64.i64.boolean", "i64", 3, ", i1 true"),
    "nx_view_offset": ("StringPositions.resume$.string.i64.i64.i64.boolean", "i64", 3, ", i1 false"),
    "nx_view_measure": ("StringPositions.slicePlan$.string.i64.i64", "i64", 2, ""),
    "nx_view_seek": ("StringPositions.seek$.string.i64.boolean", "i64", 1, ", i1 false"),
    "nx_view_scalar": ("StringScalar.read$.string.i64", "i32", 1, ""),
}


def bind_words(ir, target, *, storage=False):
    """Use the target byte order. Both zero-count intrinsics define zero as 64."""
    order = re.findall(r'^target datalayout = "([eE])-', "\n".join(target), re.M)
    assert len(order) == 1, target
    operations = {"nx_word_first_bit": "cttz" if order[0] == "e" else "ctlz"}
    if storage:
        operations["nx_word_clz"] = "ctlz"
    for name, op in operations.items():
        declaration = f"declare i32 @{name}(i64)"
        assert ir.count(declaration) == 1, name
        ir = ir.replace(declaration, f"""define i32 @{name}(i64 %word) alwaysinline {{
  %count = call i64 @llvm.{op}.i64(i64 %word, i1 false)
  %result = trunc i64 %count to i32
  ret i32 %result
}}""")
    return ir + "".join(f"\ndeclare i64 @llvm.{op}.i64(i64, i1 immarg)" for op in sorted(set(operations.values())))


def bind_readers(ir, readers=READERS):
    # Adapt only the view and the hidden parameters. Each destination
    # below is checked for a closed graph of non-owning readers.
    for symbol, (method, ty, count, extra) in readers.items():
        declaration = f"declare {ty} @{symbol}(i64" + ", i64" * count + ")"
        assert ir.count(declaration) == 1, declaration
        args = "".join(f", i64 %arg{i}" for i in range(count))
        adapter = f"""define {ty} @{symbol}(i64 %address{args}) alwaysinline {{
  %view = inttoptr i64 %address to ptr
  %error = alloca {{ i1, ptr, i64, i32, i1 }}
  store i1 false, ptr %error
  %r = call {ty} @{method}(ptr null, ptr %view{args}{extra}, ptr %error)
  ret {ty} %r
}}"""
        ir = ir.replace(declaration, adapter)
    return ir


def borrowed_readers(ir):
    """Require an acyclic graph of checked, allocation-free byte readers."""
    methods = re.findall(r'define internal \w+ @(String(?:Scalar|Search|Positions)\.[^(]+)\((.*?)(?=define |$)', ir, re.S)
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
    return names


def check(sdk, work):
    prepare_text_readers(work)
    packages = work / "packages"
    source = work / "main.nx"
    compiler = sdk / "bin/naxus-compiler"
    probe = work / "readers.ll"
    run(work, compiler, "compile", source, packages, probe)
    ir = probe.read_text()
    names = borrowed_readers(ir)
    assert {method.split("$")[0] for method in names} == {
        "StringScalar.read", "StringScalar.decode", "StringScalar.replacementWidth",
        "StringSearch.equal", "StringSearch.ends",
        "StringSearch.commonTail", "StringSearch.nonempty",
        "StringSearch.matches", "StringSearch.index", "StringSearch.present", "StringSearch.asciiWindow",
        "StringPositions.advance", "StringPositions.length", "StringPositions.countTail",
        "StringPositions.seek", "StringPositions.resume",
        "StringPositions.point", "StringPositions.asciiWidth", "StringPositions.sliceSize", "StringPositions.slicePlan",
    }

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
