"""Check the SDK, source fallback and standalone Native module behind the same ABI, and test language semantics independently."""
from pathlib import Path
import argparse
import os
import re
import runpy
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument
from map_storage import PUBLIC, storage
from map_member import SOURCE, BINDINGS, MODES, ROOT, prepare, run, symbols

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


def archive(supplied, work, from_package):
    # CI starts with a source-only package. Check its actual C member
    # and build the development archives in an isolated copy. Locally
    # start with the development SDK and replace only Map for the control.
    tools = runpy.run_path(str(Path(__file__).with_name("test-sdk.py")))
    if from_package:
        fallback = supplied
        sdk = shutil.copytree(supplied, work / "development")
        tools["build_archives"](sdk, sdk / "bin/naxus-compiler")
    else:
        sdk = supplied
        fallback = shutil.copytree(supplied, work / "fallback")
    # Compare actual bytes. The C and Naxus members export the same ABI.
    linked = storage(sdk, work / "linked")
    # The integer subscript has an inlined probe. Keep one private copy
    # of each operation for the other typed entry points in both builds.
    ir = linked.read_text()
    for op, method in (("try_get", "locate"), ("set", "write"), ("take", "take")):
        callee = f"MapStore.{method}$"
        assert sum(line.startswith("define internal ") and callee in line
                   for line in ir.splitlines()) == 1
        for ty in ("int", "bool", "f64"):
            body = ir.split(f"@naxus_map_{op}_{ty}(", 1)[1].split("\n}", 1)[0]
            assert callee in body
    tracked_ir = storage(sdk, work / "tracked", tracked=True)
    for mode, opt, suffix in MODES:
        obj = work / mode / "map.o"
        obj.parent.mkdir()
        name = f"libnaxus_core{suffix}.a"
        original = sdk / "lib" / name
        run("/usr/bin/clang", opt, "-Wno-override-module", "-c", linked, "-o", obj)
        assert run("/usr/bin/ar", "t", original).splitlines().count("map.o") == 1
        assert subprocess.check_output(["/usr/bin/ar", "p", original, "map.o"]) == obj.read_bytes()
        desktop = sdk / "lib" / f"libnaxus_desktop{suffix}.a"
        if desktop.exists() and not from_package:
            assert run("/usr/bin/ar", "t", desktop).splitlines().count("map.o") == 1
            assert subprocess.check_output(["/usr/bin/ar", "p", desktop, "map.o"]) == obj.read_bytes()
        assert sorted(symbols(obj)) == sorted("_" + name for name in PUBLIC)
        assert sorted(s[1:] for s in symbols(original) if s.startswith("_naxus_map_")) == sorted(PUBLIC)
        run("/usr/bin/clang", opt, "-Wno-override-module", "-fsanitize=address",
            "-c", tracked_ir, "-o", work / f"{mode}-tracked.o")
        run("/usr/bin/clang", opt, "-c", sdk / "runtime/naxus_map.c", "-o", obj)
        assert sorted(symbols(obj)) == sorted("_" + name for name in PUBLIC)
        control = fallback / "lib" / name
        if not from_package:
            run("/usr/bin/ar", "rcs", control, obj)
        assert run("/usr/bin/ar", "t", control).splitlines().count("map.o") == 1
        assert subprocess.check_output(["/usr/bin/ar", "p", control, "map.o"]) == obj.read_bytes()
        print(mode, "Map archive matches standard storage and control matches C")
    tools["checksums"](sdk if from_package else fallback)
    return sdk, fallback


def implementations(sdk, work, mode, member):
    return [("fallback", [sdk / "runtime/naxus_map.c"]),
            ("module", [SOURCE / "adapter.c", member]),
            ("linked", [work / f"{mode}-tracked.o"])]


def contract(sdk, work):
    for mode, opt, suffix in MODES:
        out = work / "module/out" / mode
        member = out / "map-runtime.nxi.o"
        prefix, = set(re.findall(r"^_(nxlib_[a-f0-9]{64}_)MapStore\.", "\n".join(symbols(member)), re.M))
        for label, files in implementations(sdk, work, mode, member):
            exe = work / f"{mode}-{label}"
            run("/usr/bin/clang", opt, "-fsanitize=address", "-DNX_ALLOC_PROFILE",
                "-include", ROOT / "scripts/track-alloc.h", ROOT / "scripts/track-alloc.c",
                "-I", sdk / "runtime", f'-DNX_MAP_PREFIX="{prefix}"', BINDINGS / "contract.c",
                sdk / "runtime/naxus_memory.c", *files, sdk / "runtime/naxus_rt.c", "-o", exe)
            assert tracked(exe).stdout == "ok\n"
            failures(exe, ["fail"], "")
            failures(exe, ["growth-failure"], "")
            assert any("_MapStore.locate$" in symbol for symbol in symbols(exe)) == (label == "module")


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
    target_line = 'target="js"\n' if target == "js" else ""
    (app / "naxus.toml").write_text('name="probe"\nversion="1"\nentry="main.nx"\n' + target_line)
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
        main.write_text("""class App {
          dead(k: string): int {
            let m = new Map<string, int> {};
            m.set(k, 42);
            return m[k];
          }
          run() { if (false) { console.log(this.dead("k")); } console.log(42); return 0.0; }
        }""")
        run(cli, "build", *flags, cwd=app, sdk=sdk)
        assert run(exe) == "42\n"
        assert not re.search(r"(naxus_map_|MapStore\.|nx_raw_|App\.dead)", run("nm", exe))
        method = 'read(m: Map<string, int>): int { return m["x"]; }'
        main.write_text('class App { ' + method + ' run() { console.log(42); return 0.0; } }')
        run(cli, "build", *flags, cwd=app, sdk=sdk)
        assert run(exe) == "42\n"
        assert not re.search(r"(naxus_map_|MapStore\.|nx_raw_|App\.read)", run("nm", exe))
        main.write_text('class App { ' + method + ' run() { let m = new Map<string, int> {}; '
                        'm.set("x", 42); console.log(this.read(m)); return 0.0; } }')
        run(cli, "build", *flags, cwd=app, sdk=sdk)
        assert run(exe) == "42\n"
        assert "_naxus_map_new" in symbols(exe)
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


def diagnostics(native, comparison, work):
    for target, sdk in (("native", native), ("js", comparison)):
        app = project(work, "bad-" + target, target)
        main = app / "main.nx"
        for body, error in [('m.get(1);', "expected string key"),
                            ('if (false) { m.get(1); }', "expected string key"), ('m.size(1);', "unexpected map arguments"),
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
        for label, files in implementations(sdk, work, mode, member):
            exe = work / f"{mode}-{label}-owned"
            run("/usr/bin/clang", opt, "-Wno-override-module", "-fsanitize=address", "-DNX_ALLOC_PROFILE",
                "-include", ROOT / "scripts/track-alloc.h", ROOT / "scripts/track-alloc.c", ir,
                "-I", sdk / "runtime", f'-DNX_MAP_PREFIX="{prefix}"',
                *files, sdk / "runtime/naxus_rt.c", "-o", exe)
            failures(exe, [], ACCESS)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("comparison", type=Path, nargs="?",
                        help="Prebuilt comparison SDK for standalone JS diagnostics only")
    parser.add_argument("--from-package", action="store_true",
                        help="Verify a packaged C control and assemble the development SDK separately")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="naxus-map-") as folder:
        work = Path(folder)
        sdk, fallback = archive(args.sdk.resolve(), work, args.from_package)
        trial = prepare(sdk, work)
        contract(sdk, work)
        language(sdk, work, "regular")
        language(fallback, work, "fallback")
        language(trial, work, "trial")
        if args.comparison:
            comparison = args.comparison.resolve()
        else:
            comparison = work / "comparison"
            builder = Path(__file__).with_name("build-comparison.py")
            subprocess.run([sys.executable, "-B", builder, args.sdk.resolve(), comparison], check=True)
        diagnostics(sdk, comparison, work)
        ownership(sdk, work)
