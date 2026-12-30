"""Compare List storage at the Native ABI and through unmodified SDK clients."""
from pathlib import Path
import os
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from list_member import CC, ROOT, member, prepare

MODES = (("debug", "-O0", ()), ("release", "-O2", ("--release",)))
CASES = {
    "widths": ("""
        let small = new List<int> {};
        let wide = new List<i64> {};
        for (let i = 0; i < 129; i = i + 1) {
          small.add(i);
          wide.add(i64(9007199254740993) + i64(i));
        }
        console.log(sizeOf<int>());
        console.log(sizeOf<i64>());
        console.log(small[128]);
        console.log(wide[128]);""", "4\n8\n128\n9007199254741121\n"),
    "borrow": ("""
        let words = new List<string> {};
        words.add("先頭");
        for (let i = 1; i < 65; i = i + 1) { words.add(words[0]); }
        console.log(words[64]);
        console.log(words.length());""", "先頭\n65\n"),
    "empty": ("", ""),
    "text": ('console.log("空".length());', "1\n"),
    "dead": ("if (false) { let xs = new List<int> {}; xs.add(42); }", ""),
}


def run(cwd, *args, env=None):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=90, env=env)
    assert p.returncode == 0, (args, p.stdout[:300], p.stderr[:1600])
    return p


def boundary(sdk, work, candidate):
    work.mkdir()
    runtime = sdk / "runtime"
    source = runtime / "naxus_list.c"
    if candidate:
        source = member(sdk, work / "tracked", tracked=True)
        # As in test-allocators.py, ask clang to instrument IR loads as well.
        ir = re.sub(r"^(define [^\n]*?) \{$", r"\1 sanitize_address {", source.read_text(), flags=re.M)
        assert "sanitize_address" in ir
        source.write_text(ir)
    profiles = []
    for mode, opt, _ in MODES:
        exe = work / mode
        common = [CC, "-I", runtime, opt, "-Wno-override-module", "-fsanitize=address,undefined",
                  "-fno-sanitize-recover=all"]
        archive = sdk / "lib" / ("libnaxus_core" + ("_debug" if mode == "debug" else "") + ".a")
        run(ROOT, *common, "scripts/bootstrap/list-failure.c", archive, "-o", exe)
        run(work, exe)
        run(ROOT, *common, "-DNX_ALLOC_PROFILE", "-include", "scripts/track-alloc.h",
            "scripts/track-alloc.c", "scripts/bootstrap/list-abi.c", source,
            runtime / "naxus_rt.c", "-o", exe)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        for args in ([], ["inject"]):
            p = run(work, exe, *args, env=env)
            assert p.stdout == ("" if args else "ok\n") and p.stderr.endswith("remaining=0 live=0\n"), p
            print(mode, "Naxus" if candidate else "C", args, p.stderr.strip(), flush=True)
        count = int(re.search(r"allocations=(\d+)", p.stderr)[1])
        assert count >= 12
        profiles.append(p.stderr)
        for at in range(1, count + 1):
            failed = run(work, exe, "inject", env={**env, "NX_FAIL_AT": str(at)})
            assert failed.stderr.endswith("remaining=0 live=0\n"), (at, failed)
            assert f"allocations={at-1} " in failed.stderr, (at, failed)
    return profiles


def clients(sdk, work):
    work.mkdir()
    entry = work / "main.nx"
    records = {}
    for mode, _, flags in MODES:
        for label, (body, expected) in CASES.items():
            entry.write_text("class App { run() { " + body + " return 0.0; } }")
            out = work / (mode + "-" + label)
            run(work, sdk / "bin/naxus-compiler", "build", entry, sdk, out, *flags)
            ir = (out / "main.ll").read_bytes()
            exe = out / "naxus"
            assert run(work, exe).stdout == expected
            symbols = run(work, "nm", exe).stdout
            deps = run(work, "otool", "-L", exe).stdout.splitlines()[1:]
            if label == "widths":
                assert b"getelementptr (i32, ptr null, i32 1)" in ir
                assert b"getelementptr (i64, ptr null, i32 1)" in ir
                assert symbols.count(" T _naxus_list_value_push\n") == 1
            elif label == "borrow":
                assert symbols.count(" T _naxus_list_string_push\n") == 1
            else:
                assert b"@naxus_list_" not in ir and "naxus_list_" not in symbols
                records[mode, label, "unused"] = exe.read_bytes()
            records[mode, label] = ir, deps
    return records


def stages(sdk, work):
    for mode, _, flags in MODES:
        driver = sdk / "bin/naxus-compiler"
        products = []
        for stage in (2, 3):
            dest = work / f"{mode}-{stage}"
            subprocess.run([driver, "build", ROOT / "src/main.nx", sdk, dest, *flags],
                           cwd=ROOT.parent, check=True, timeout=600)
            driver = dest / "naxus"
            products.append(dest)
        for name in ("main.ll", "main.o", "naxus"):
            assert (products[0] / name).read_bytes() == (products[1] / name).read_bytes(), (mode, name)
        assert run(work, "nm", driver).stdout.count(" T _naxus_list_value_push\n") == 1
        print(mode, "List self-build passed", flush=True)


def test(sdk, work):
    trial = prepare(sdk, work)
    assert boundary(sdk, work / "reference", False) == boundary(trial, work / "candidate", True)
    assert clients(sdk, work / "client-before") == clients(trial, work / "client-after")
    print("List layouts, lifetime, failure sweep, client IR and unused controls passed")
    if "--self-build" in sys.argv:
        stages(trial, work)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    with TemporaryDirectory() as folder:
        test(Path(sys.argv[1]).resolve(), Path(folder).resolve())
