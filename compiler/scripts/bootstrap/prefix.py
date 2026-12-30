"""Check the existing string operation at both sides of the native ABI."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument
from prefix_member import ABI, IMPL, candidate, installed, replace

ROOT = Path(__file__).resolve().parents[2]
CASES = [
    ("", "", True), ("", "x", False), ("a", "", True), ("a", "a", True),
    ("ab", "abc", False), ("A", "a", False), ("abc", "b", False),
    ("a" * 4000 + "x", "a" * 4000, True), ("a" * 4000 + "x", "a" * 4000 + "y", False),
    ("日𐐀本", "日𐐀", True), ("é", "é", False), ("é", "e", True),
    ("𐐀", "𐐁", False), ("�", "�", True),
]
DYNAMIC = """import { Process } from '@naxus/process/process';
class App {
  constructor(private process: Process) {}
  run() {
    let args = this.process.args();
    if (args[0].startsWith(args[1])) { return 0.0; }
    return 1.0;
  }
}"""
LOOP = """class App {
  run() {
    let text = "日𐐀本";
    let count = 0;
    for (let i = 0; i < 7; i = i + 1) {
      if (text.startsWith("日𐐀")) { count = count + 1; }
    }
    console.log(count);
    return 0.0;
  }
}"""
MODES = (("debug", "-O0", []), ("release", "-O2", ["--release"]))


def run(cwd, *cmd, status=0, env=None):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=60, env=env)
    assert p.returncode == status, (cmd, status, p)
    return (p.stdout + p.stderr).decode()


def literals():
    # Keep the entry within the literal-query budget.
    expressions = "".join(f'if ("{s}".startsWith("{p}") == {str(not ok).lower()}) '
                          f'{{ return {i}.0; }}\n' for i, (s, p, ok) in enumerate(CASES, 1))
    return "class App { run() {\n" + expressions + "return 0.0; } }"


def exercise(sdk, work, member=None, legacy=False, development=False):
    work.mkdir()
    print("development" if development else "Naxus" if member else "C", "prefix implementation")
    profiles = []
    compiler = sdk / "bin/naxus-compiler"
    main = work / "main.nx"
    symbol = ABI

    def build(name, source, mode, flags):
        main.write_text(source)
        out = work / (mode + "-" + name)
        run(work, compiler, "build", main, sdk, out, *flags)
        return out / "naxus", (out / "main.ll").read_text()

    for mode, opt, flags in MODES:
        exe, ir = build("literal", literals(), mode, flags)
        assert not run(work, exe)
        assert "call i64 @naxus_string_starts_with" not in ir
        if not legacy:
            assert IMPL not in ir and ABI not in ir and "nx_text_byte" not in ir
        # Source files are strict UTF-8. Malformed bytes never reach folding.
        main.write_bytes(b'class App { run() { if ("a\x80".startsWith("a")) { return 0.0; } return 1.0; } }')
        dest = work / (mode + "-bad")
        diagnostic = run(work, compiler, "build", main, sdk, dest, *flags, status=2)
        assert "readText" in diagnostic and not (dest / "naxus").exists(), diagnostic

        exe, ir = build("parameter", DYNAMIC, mode, flags)
        assert "call i64 @" + symbol + "(" in ir
        for s, p, ok in CASES:
            assert not run(work, exe, s, p, status=int(not ok))
        assert not run(work, exe, b"\x80", b"", status=2)
        assert ir.count("declare i64 @" + ABI + "(ptr, ptr)") == 1
        symbols = run(work, "nm", exe).splitlines()
        assert sum(line.endswith(" _" + ABI) for line in symbols) == 1
        if development:
            assert IMPL not in ir and not any(IMPL in line for line in symbols)
            suffix = "_debug" if mode == "debug" else ""
            archive = sdk / "lib" / f"libnaxus_core{suffix}.a"
            run(work, "/usr/bin/ar", "x", archive, ABI + ".o")
            member = work / (ABI + ".o")
            assert run(work, "nm", "-gUj", member).splitlines() == ["_" + ABI]
            assert not run(work, "nm", "-uj", member)
        elif member is None:
            assert IMPL not in ir and not any(IMPL in line for line in symbols)
            assert sum(line.endswith(" _nx_text_matches_at") for line in symbols) <= 1
        elif mode == "debug":
            assert sum(line.endswith(" _" + IMPL) for line in symbols) == 1
        # Invalid UTF-8 is rejected by argv too. Pass length-delimited raw
        # borrowed views directly, with the very same compiled method.
        probe = work / (mode + ".ll")
        probe.write_text(ir + f" define i64 @prefix_probe(ptr %a, ptr %b) {{ "
                         f"%r = call i64 @{symbol}(ptr %a, ptr %b) ret i64 %r }}")
        instrument(probe)
        tracked = work / (mode + "-asan")
        rt = "rt" if legacy else "rt_native"
        extra = [] if legacy else [member or sdk / "runtime/naxus_legacy_prefix.c"]
        run(ROOT, "/usr/bin/clang", "-Wno-override-module", opt, "-fsanitize=address,undefined",
            "-DNX_ALLOC_PROFILE", "-include", "scripts/track-alloc.h", "scripts/track-alloc.c",
            probe, "scripts/bootstrap/prefix-abi.c", *extra,
            *(sdk / f"runtime/naxus_{unit}.c" for unit in (rt, "list", "process")), "-o", tracked)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        measured = run(work, tracked, "日𐐀", "日", env=env)
        assert measured.endswith("remaining=0 live=0\n"), measured
        profiles.append(measured)
        calls = int(re.search(r"allocations=(\d+)", measured)[1])
        assert calls > 0
        for at in range(1, calls + 1):
            env["NX_FAIL_AT"] = str(at)
            failure = run(work, tracked, "日𐐀", "日", status=1, env=env)
            assert "OutOfMemoryError" in failure and failure.endswith("remaining=0 live=0\n"), (at, failure)
        print(mode, measured.strip())

        for changed in (False, True):
            code = LOOP.replace("count + 1;", 'count + 1; text = "x";') if changed else LOOP
            exe, ir = build("changed" if changed else "hoisted", code, mode, flags)
            assert run(work, exe) == ("1\n" if changed else "7\n")
            entry = ir.split("define i32 @main(")[1].split("define ")[0]
            call = "call i64 @" + symbol + "("
            assert entry.count(call) == 1, entry
            assert (entry.index(call) > entry.index("br label %test")) == changed

        if not legacy:
            exe, ir = build("unused", 'class App { unused(s: string): boolean { return s.startsWith("a"); } '
                            'run() { return 0.0; } }', mode, flags)
            assert not run(work, exe)
            assert "starts_with" not in ir and "starts_with" not in run(work, "nm", exe)
        for name, expr in (("empty", ""), ("text", 'console.log("日".length());'),
                           ("dead", 'if (false) { if ("abc".startsWith("x")) { return 1.0; } }')):
            exe, ir = build(name, "class App { run() { " + expr + "return 0.0; } }", mode, flags)
            assert run(work, exe) == ("1\n" if name == "text" else "")
            if not legacy:
                symbols = run(work, "nm", exe)
                for key in (IMPL, "naxus_string_starts_with", "nx_text_byte", "nx_text_size", "nx_text_word",
                            "StringPositions.", "StringSearch.", "StringScalar.", "StringSlice.", "StringStorage.",
                            "OwnedSlice.", "BorrowedSlice.", "nx_view_"):
                    assert key not in ir and key not in symbols, (name, key)
        print(mode, len(CASES), "constant and runtime prefix pairs, invalid inputs and unused controls passed")
    return profiles


def source_sdk(sdk, work):
    # The source-only route is used for isolated Stage 2/3 builds. Inspect
    # the link plan itself, before any dead stripping by the system linker.
    root = work / "source-sdk"
    (root / "lib").mkdir(parents=True)
    for name in ("packages", "runtime"):
        shutil.copytree(sdk / name, root / name)
    shutil.copy2(sdk / "lib/libnaxus_llvm.dylib", root / "lib")
    compiler = sdk / "bin/naxus-compiler"
    main = work / "main.nx"
    for mode, _, flags in MODES:
        for name, code, unit in (("runtime", DYNAMIC, "rt"), ("hoist", LOOP, "rt"),
                                 ("fold", 'class App { run() { if ("A".startsWith("A")) { return 0.0; } '
                                          'return 1.0; } }', "rt_native")):
            main.write_text(code)
            output = work / (mode + "-source-" + name)
            trace = run(work, compiler, "build", main, root, output, *flags,
                        env={**os.environ, "NAXUS_BOOTSTRAP_TRACE": "1"})
            link = trace.splitlines()[-1].split("\t")
            units = [Path(arg).name for arg in link if Path(arg).name in ("naxus_rt.c", "naxus_rt_native.c")]
            assert units == ["naxus_" + unit + ".c"], link
            exe = output / "naxus"
            assert run(work, exe, "Abc", "A") == ("7\n" if name == "hoist" else "")
            assert (ABI in run(work, "nm", exe)) == (unit == "rt")


def prepare(sdk, work):
    # The prototype stays outside the distributed SDK. Only the independent
    # trial gets this package tree and a replacement core archive member.
    trial = work / "trial"
    shutil.copytree(sdk, trial)
    overlay = work / "packages"
    shutil.copytree(ROOT / "standard/text", overlay / "@naxus/text")
    member = candidate(sdk / "bin/naxus-compiler", work, overlay)
    replace(trial, work, member)
    return trial, member


def self_build(sdk, work):
    trial, _ = prepare(sdk, work)
    generations(sdk, trial, work, "Naxus prefix")


def generations(sdk, trial, work, label, required=()):
    # Use the second-generation compiler to build itself against the
    # same trial. Literal folding itself then uses the selected members.
    for mode, _, flags in MODES:
        driver = sdk / "bin/naxus-compiler"
        products = []
        for stage in (2, 3):
            dest = work / f"{mode}-{stage}"
            subprocess.run([driver, "build", ROOT / "src/main.nx", trial, dest, *flags],
                           cwd=ROOT.parent, check=True, timeout=600)
            driver = dest / "naxus"
            products.append(dest)
        for name in ("main.ll", "main.o", "naxus"):
            assert (products[0] / name).read_bytes() == (products[1] / name).read_bytes(), (mode, name)
        symbols = run(work, "nm", driver)
        for name in (ABI, *required):
            assert symbols.count(" T _" + name + "\n") == 1, (mode, name)
        main = work / "main.nx"
        main.write_text(literals())
        output = work / (mode + "-folded")
        run(work, driver, "build", main, trial, output, *flags)
        assert ABI not in (output / "main.ll").read_text()
        assert not run(work, output / "naxus")
        print(mode, label, "self-build and compiler literal parity passed", flush=True)


def test(sdk, work, legacy=False):
    # Retain all checks against the independent C reference and the raw
    # Naxus candidate. Also exercise the exact installed archive member.
    development = not legacy and installed(sdk)
    reference = sdk
    if development:
        reference = shutil.copytree(sdk, work / "reference-sdk")
        replace(reference, work, sdk / "runtime/naxus_legacy_prefix.c")
    profiles = exercise(reference, work / "reference", legacy=legacy)
    if development:
        assert exercise(sdk, work / "installed", development=True) == profiles
    if not legacy:
        source_sdk(sdk, work)
        trial, member = prepare(sdk, work)
        assert exercise(trial, work / "standard", member) == profiles


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    with TemporaryDirectory() as tmp:
        sdk = Path(sys.argv[1]).resolve()
        if "--self-build" in sys.argv:
            self_build(sdk, Path(tmp).resolve())
        else:
            test(sdk, Path(tmp).resolve(), "--legacy" in sys.argv)
