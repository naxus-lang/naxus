"""Check field ownership and borrowed C data with the self-hosted SDK."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument

ROOT = Path(__file__).resolve().parents[2]
CC = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
IO = ["scripts/io/track-io.c"]
DROP = "drop 2\ndrop 1\n"
OUTPUT = "2\n3\n1\ntitle\n25\n1\n0\n0\n0\n0\n6\n232\n記事\n"


def run(*args, status=0, fail=0):
    env = dict(os.environ, NX_FAIL_AT=str(fail))
    p = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=30, env=env)
    assert p.returncode == status, (args, p.returncode, p.stdout, p.stderr)
    return p


def binaries(ir, *sources):
    instrument(ir)
    for opt in ("-O0", "-O2"):
        exe = ir.with_name(ir.stem + opt)
        run(*CC, opt, "-Wno-override-module", "-fsanitize=address,undefined",
            "-DNX_ALLOC_PROFILE", "-include", "scripts/track-alloc.h",
            "scripts/track-alloc.c", ir, "runtime/naxus_rt.c", "runtime/naxus_list.c",
            *sources, "-o", exe)
        yield exe


def clean(p, *, pq=False):
    assert "remaining=0 live=0\n" in p.stderr, p
    if pq:
        assert p.stderr.splitlines().count("clear") == 1, p
    else:
        assert "descriptors=0\n" in p.stderr, p
    assert "runtime error:" not in p.stderr, p


def check(work, sdk, libpq):
    driver = sdk / "bin/naxus-compiler"
    entry = work / "main.nx"

    def verify(label, text, reason="", point=None, *, exact=False):
        entry.write_text(text)
        ir = work / (label + ".ll")
        for verb in ("check", "compile"):
            args = [driver, verb, entry, sdk / "packages"]
            if verb == "compile":
                args.append(ir)
            result = run(*args, status=int(bool(reason)))
            if reason:
                lines = result.stdout.splitlines()
                assert reason in lines[3] and not ir.exists(), (label, result)
                if exact:
                    assert lines[3] == reason, (label, lines)
                if point:
                    assert (Path(lines[0]).name, int(lines[1]), int(lines[2])) == point, (label, lines)
        return ir

    # Consume the exact CLI/LSP inputs while their edited imports are on disk.
    sys.path.insert(0, str(ROOT.parent / "tools/lsp/scripts"))
    from language_cases import cases
    invalid = {
        "handle-move": ("use of moved value", ("main.nx", 3, 24)),
        "handle-type": ("expected NativeHandle<Other>", ("pair.nx", 7, 22)),
        "handle-drop": ("cannot call a release function directly", ("pair.nx", 7, 15)),
        "handle-release": ("invalid release function test_drop for NativeHandle<Probe>", ("test-ffi.nx", 12, 17)),
    }
    valid = ""
    for name, source in cases(work):
        if name == "handle-ok":
            valid = source
            ok = verify(name, source)
        elif name.startswith("handle-"):
            verify(name, source, *invalid.pop(name))
    assert valid and not invalid
    verify("list-move", "class App { run() { let a = new List<int> {}; let b = a; return double(a.length()); } }",
           "変数 `a` は所有権が移動済みのため参照できません", exact=True)
    verify("chain-move", valid.replace("let b = a;", "let b = a; let c = b;"), "use of moved value")
    pair = work / "pair.nx"
    original = pair.read_text()
    for label, body, reason in (
        ("escape", "let h = this.first;", "cannot escape"),
        ("replace", "this.first = test_new(3);", "direct field initialization"),
        ("temporary", "let n = test_id(test_new(3));", "direct field initialization"),
    ):
        pair.write_text(original.replace("return test_id", body + " return test_id"))
        verify(label, valid, reason)
    pair.write_text(original)
    verify("standalone", valid.replace("let a =", "let h = test_new(3); let a ="), "direct field initialization")
    ffi = work / "test-ffi.nx"
    declarations = ffi.read_text()
    ffi.write_text(declarations.replace("test_new(id: int): NativeHandle<Probe>",
                                        "test_new(id: int): NativeHandle<Other>"))
    verify("wrong-factory", valid, "field type mismatch")
    ffi.write_text(declarations.replace('NativeResource("test_drop")', 'NativeResource("other_drop")'))
    verify("wrong-release", valid, "invalid release function")
    ffi.write_text(declarations)

    (work / "syntax-error.nx").write_text("struct SyntaxError { phase: string; offset: int; }")
    throw = 'throw new SyntaxError { phase: "parse", offset: 1 };'
    source = "import { SyntaxError } from './syntax-error.nx';\n" + valid
    partial = verify("partial", source.replace("run()", "second(): int { " + throw + " } run()")
                     .replace("test_new(2)", "test_new(this.second())"))
    thrown = verify("throw", source.replace("return 0.0;", throw))
    early = verify("early", valid.replace("console.log(b.id());", "if (b.id() == 1) { return 0.0; }"))
    multiple = verify("multiple", valid.replace("let b = a;", """let b = a;
        let c = new Pair { first: test_new(3), last: test_new(4) };"""))
    for ir, output, status in ((ok, "1\n" + DROP, 0), (early, DROP, 0),
                               (multiple, "1\ndrop 4\ndrop 3\n" + DROP, 0),
                               (thrown, "1\n" + DROP, 1), (partial, "drop 1\n", 1)):
        for exe in binaries(ir, *IO):
            p = run(exe, status=status)
            assert p.stdout == output, p
            if status:
                assert "unhandled error" in p.stderr, p
            clean(p)
            if ir == ok:
                for fail, expected in enumerate(("", "", "drop 1\n"), 1):
                    p = run(exe, status=1, fail=fail)
                    assert p.stdout == expected, p
                    assert ("OutOfMemoryError" if fail == 1 else "InvalidHandleError") in p.stderr, p
                    clean(p)
    print("NativeHandle: exact diagnostics, moves, return, throw, partial initialization and failure cleanup OK")

    shutil.copyfile(ROOT / "scripts/ffi/pq-ffi.nx", work / "pq-ffi.nx")
    source = (ROOT / "scripts/ffi/main.nx").read_text()
    ir = verify("rows", source)
    call = "console.log(int(PQftype(r, i32(0))));"
    verify("live", source.replace(call, call + " console.log(cCopy(name));"), "still borrowed")
    loop = source.replace(call, "").replace("row + 1) {", "row + 1) { console.log(cCopy(name));")
    verify("back-edge", loop, "still borrowed")
    verify("no-return", source.replace("return cCopyBytes(data, int(n));", "console.log(0);"), "expected return")
    print("C loans: last use, loop back edge, unsafe tail and missing return OK")
    # An ordinary method may reborrow a narrowed handle, but never take
    # the caller's release slot. Exercise the same result before and after it.
    helpers = """
  oid(r: NativeHandle<Result>): int { return int(PQftype(r, i32(0))); }
  forward(r: NativeHandle<Result>): int { return this.oid(r); }
"""
    borrowed = source.replace("fixture_rows,", "Result, PQclear, fixture_rows,").replace(
        "class App {", "class App {" + helpers).replace(call, "console.log(this.forward(r));")
    ordinary = verify("ordinary", borrowed)
    verify("aliased-loan", borrowed.replace("Result, PQclear,", "Result as Answer, PQclear,").replace(
        "NativeHandle<Result>", "NativeHandle<Answer>"))
    verify("wrong-type-name", borrowed.replace("NativeHandle<Result>", "NativeHandle<PQclear>"),
           "unknown native resource")
    check = 'if (r == null) { return "missing result"; }'
    before = 'console.log(int(PQresultStatus(r)));'
    verify("nullable-loan", borrowed.replace(check, "").replace(before, "console.log(this.oid(r));"),
           "check nullable")
    verify("direct-loan", borrowed.replace("this.forward(r)", "this.forward(fixture_rows())"),
           "expected handle initializer")
    verify("live-loan", borrowed.replace("console.log(this.forward(r));",
           "console.log(this.forward(r)); console.log(cCopy(name));"), "still borrowed")
    verify("pending-loan", borrowed.replace("cCopyBytes(data, int(n))",
           "cCopyBytes(PQgetvalue(r, i32(2), i32(0)), this.forward(r))"), "argument invalidated")
    double = borrowed.replace("forward(r: NativeHandle<Result>)", "forward(r: NativeHandle<Result>, b: NativeHandle<Result>)")
    verify("double-loan", double.replace("this.forward(r)", "this.forward(r, r)"), "duplicate C handle borrow")
    for name, change, error in [
        ("copy", "let other = r;", "cannot copy C resource"),
        ("drop", "PQclear(r);", "automatic C handle release"),
    ]:
        verify("borrow-" + name, borrowed.replace("return this.oid(r);", change + " return this.oid(r);"), error)
    verify("borrow-return", borrowed.replace("int { return this.oid(r); }",
           "NativeHandle<Result> { return r; }"), "unsupported result")
    (work / "other-ffi.nx").write_text("""import { NativeResource } from '@naxus/io/native-resource';
@NativeResource("other_clear")
extern type Different;
extern "C" function other_clear(value: NativeHandle<Different>): void;
""")
    other = borrowed.replace("Result, PQclear,", "PQclear,")
    verify("wrong-resource", "import { Different as Result } from './other-ffi.nx';\n" + other, "type mismatch")
    print("C handle method parameters: nested borrow, identity and rejection cases OK")
    if libpq:
        for case in (ir, ordinary):
            offline(case)


def offline(ir):
    ir.write_text(ir.read_text().replace("@PQclear(", "@tracked_clear("))
    inc = run("pg_config", "--includedir").stdout.strip()
    lib = run("pg_config", "--libdir").stdout.strip()
    for exe in binaries(ir, "scripts/ffi/rows.c", "scripts/bootstrap/fixtures/c-abi/track-pq.c",
                        "-I" + inc, "-L" + lib, "-lpq"):
        p = run(exe)
        assert p.stdout == OUTPUT, p
        clean(p, pq=True)
        count = int(re.search(r"allocations=(\d+)", p.stderr)[1])
        assert count > 0
        for fail in range(1, count + 1):
            p = run(exe, status=1, fail=fail)
            assert "OutOfMemoryError" in p.stderr, p
            clean(p, pq=True)
        print("offline libpq: output and one PQclear on success and", count, "failures OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--libpq", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        check(Path(tmp).resolve(), args.sdk.resolve(), args.libpq)
