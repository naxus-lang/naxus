"""Use both maps behind the same ABI, and test language semantics independently."""
from pathlib import Path
import os
import re
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument
from map_member import BINDINGS, MODES, ROOT, prepare, run, symbols

FIXTURES = ROOT / "scripts/bootstrap/fixtures/map"
STORAGE = "0\n-2147483648\n9007199254740993\n0\nold\nnew\n3\n4\n0\n"
ACCESS = "0\n-2147483648\n42\n1\n9007199254740993\n0\n0\n日本\n日本\n次\n3\n4\n0\n"


def tracked(exe, args=(), fail=None):
    env = os.environ.copy()
    env.pop("NX_FAIL_AT", None)
    if fail is not None:
        env["NX_FAIL_AT"] = str(fail)
    p = subprocess.run([exe, *args], env=env, capture_output=True, text=True, timeout=20)
    assert p.stderr.endswith("remaining=0 live=0\n"), (exe, fail, p)
    if fail and not args:
        assert p.returncode == 1 and "OutOfMemoryError" in p.stderr + p.stdout, (fail, p)
    else:
        assert not p.returncode, (fail, p)
    return p


def failures(exe, args, expected):
    result = tracked(exe, args)
    assert result.stdout == expected, result
    attempts = int(re.search(r"allocations=(\d+)", result.stderr)[1])
    assert attempts > 3, attempts
    for position in range(1, attempts + 1):
        tracked(exe, args, position)
    print(exe.name, result.stderr.strip(), "failed individually", flush=True)


def contract(sdk, work):
    for mode, opt, suffix in MODES:
        out = work / "module/out" / mode
        member = out / "map-runtime.nxi.o"
        prefix, = set(re.findall(r"^_(nxlib_[a-f0-9]{64}_)MapStore\.", "\n".join(symbols(member)), re.M))
        for label, files in [("regular", [sdk / "runtime/naxus_map.c"]),
                             ("module", [BINDINGS / "adapter.c", member])]:
            exe = work / f"{mode}-{label}"
            run("/usr/bin/clang", opt, "-fsanitize=address", "-DNX_ALLOC_PROFILE",
                "-include", ROOT / "scripts/track-alloc.h", ROOT / "scripts/track-alloc.c",
                "-I", sdk / "runtime", f'-DNX_MAP_PREFIX="{prefix}"', BINDINGS / "contract.c",
                sdk / "runtime/naxus_memory.c", *files, sdk / "runtime/naxus_rt.c", "-o", exe)
            assert tracked(exe).stdout == "ok\n"
            failures(exe, ["fail"], "")
            assert ("_MapStore.locate$" in run("nm", exe)) == (label == "module")


def example(sdk, work, label):
    for mode, _, suffix in MODES:
        dest = work / f"example-{label}-{mode}"
        flags = [] if suffix else ["--release"]
        run(sdk / "bin/naxus-compiler", "build", ROOT / "examples/map/main.nx", sdk, dest, *flags, sdk=sdk)
        result = subprocess.run([dest / "naxus"], capture_output=True, timeout=10)
        assert result.returncode == 225 and not result.stdout, result


def project(root, name, target):
    app = root / name
    app.mkdir()
    (app / "naxus.toml").write_text(f'name="probe"\nversion="1"\nentry="main.nx"\ntarget="{target}"\n')
    shutil.copy2(FIXTURES / "point.nx", app / "point.nx")
    return app


def program(body):
    return 'class App { run() { let m = new Map<string, int> {}; ' + body + ' return 0.0; } }'


def language(sdk, work, label):
    example(sdk, work, label)
    cli = sdk / "bin/naxus"
    app = project(work, "app-" + label, "native")
    main = app / "main.nx"
    for mode, opt, suffix in MODES:
        flags = [] if suffix else ["--release"]
        dest = app / "out" / mode
        exe = dest / "probe"
        for name, expected in [("storage", STORAGE), ("access", ACCESS)]:
            shutil.copy2(FIXTURES / (name + ".nx"), main)
            run(cli, "build", *flags, cwd=app, sdk=sdk)
            assert run(exe) == expected
            table = symbols(exe)
            assert table.count("_naxus_map_new") == 1
            assert any("MapStore." in s for s in table) == (label == "trial")
        main.write_text('class App { run() { console.log(42); return 0.0; } }')
        run(cli, "build", *flags, cwd=app, sdk=sdk)
        assert run(exe) == "42\n"
        assert not re.search(r"(naxus_map_|MapStore\.|nx_raw_)", run("nm", exe))
        for ty, read in [("int", 'console.log(m["none"]);'), ("i64", 'console.log(m["none"]);'),
                         ("string", 'console.log(m["none"]);'), ("Point", 'let q = m["none"]; console.log(q.x);'),
                         ("boolean", 'if (m["none"]) { return 1.0; }'), ("double", 'console.log(m["none"]);'),
                         ("int", 'm.set("k", 0); m.delete("k"); console.log(m["k"]);'),
                         ("int", 'let k = 0; if (k > 0) { m.set("k", 1); } console.log(m["k"]);'),
                         ("int", 'let t = 0; for (let i = 0; i < 1; i = i + 1) { t = t + m["x"]; } console.log(t);')]:
            main.write_text("import { Point } from './point.nx';\n" + program(read).replace("string, int", "string, " + ty))
            run(cli, "build", *flags, cwd=app, sdk=sdk)
            p = subprocess.run([exe], capture_output=True, timeout=10)
            assert p.returncode in (-signal.SIGILL, -signal.SIGTRAP) and not p.stdout, (ty, p)
        print(mode, label, "Map API, missing-key traps, unused linkage passed")


def diagnostics(sdk, work):
    for target in ("native", "js"):
        app = project(work, "bad-" + target, target)
        main = app / "main.nx"
        for body, error in [('m.get(1);', "expected string key"), ('m.size(1);', "unexpected map arguments"),
                            ('m.delete();', "expected one map key"), ('m.has("x", "y");', "expected one map key"),
                            ('m["k"] = "bad";', "map value type mismatch"),
                            ('let x = m.get("k"); console.log(x + 1);', "check nullable map result first"),
                            ('let x = m.get("k"); if (x == null) { console.log(1); } console.log(x + 1);',
                             "check nullable map result first")]:
            main.write_text(program(body))
            p = subprocess.run([sdk / "bin/naxus", "check"], cwd=app, text=True,
                               capture_output=True, timeout=20, env=dict(os.environ, NAXUS_SDK=str(sdk)))
            assert p.returncode == 1 and error in p.stdout + p.stderr, (body, p)
        if target == "js":
            shutil.copy2(FIXTURES / "access.nx", main)
            for flags in (["check"], ["build"], ["build", "--release"]):
                p = subprocess.run([sdk / "bin/naxus", *flags], cwd=app, text=True,
                                   capture_output=True, timeout=20, env=dict(os.environ, NAXUS_SDK=str(sdk)))
                assert p.returncode == 1 and "NX2603 unsupported JS operation: map:new" in p.stdout + p.stderr, p
                assert not list(app.rglob("main.mjs"))


def ownership(sdk, work):
    ir = work / "owned.ll"
    app = work / "app-regular"
    shutil.copy2(FIXTURES / "access.nx", app / "main.nx")
    run(sdk / "bin/naxus", "compile", "main.nx", "-o", ir, cwd=app, sdk=sdk)
    run("llvm-as", ir, "-o", os.devnull)
    instrument(ir)
    for mode, opt, _ in MODES:
        member = work / "module/out" / mode / "map-runtime.nxi.o"
        prefix, = set(re.findall(r"^_(nxlib_[a-f0-9]{64}_)MapStore\.", "\n".join(symbols(member)), re.M))
        for label, files in [("regular", [sdk / "runtime/naxus_map.c"]),
                             ("module", [BINDINGS / "adapter.c", member])]:
            exe = work / f"{mode}-{label}-owned"
            run("/usr/bin/clang", opt, "-Wno-override-module", "-fsanitize=address", "-DNX_ALLOC_PROFILE",
                "-include", ROOT / "scripts/track-alloc.h", ROOT / "scripts/track-alloc.c", ir,
                "-I", sdk / "runtime", f'-DNX_MAP_PREFIX="{prefix}"',
                *files, sdk / "runtime/naxus_rt.c", "-o", exe)
            failures(exe, [], ACCESS)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory(prefix="naxus-map-") as folder:
        work = Path(folder)
        trial = prepare(sdk, work)
        contract(sdk, work)
        language(sdk, work, "regular")
        language(trial, work, "trial")
        diagnostics(sdk, work)
        ownership(sdk, work)
