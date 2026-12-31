"""Build in a fresh SDK tree and compare unmodified Stage 2 and 3 artifacts."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import argparse
import json
import os
from pathlib import Path
import platform
import runpy
import shutil
import subprocess
import tempfile
from threading import Lock
import time

ROOT = Path(__file__).resolve().parents[2]
PRODUCTS = ("main.ll", "main.o", "naxus")
boundaries = runpy.run_path(str(Path(__file__).with_name("tooling_boundaries.py")))


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def output(*args):
    return subprocess.check_output(args, text=True, cwd=ROOT).strip()


def snapshot(work):
    for name in ("naxus-compiler/src", "examples/io", "examples/kv", "examples/json-list", "examples/http"):
        for source in (ROOT / name.removeprefix("naxus-compiler/")).rglob("*.nx"):
            target = work / name / source.relative_to(ROOT / name.removeprefix("naxus-compiler/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    shutil.copyfile(ROOT / "naxus.toml", work / "naxus-compiler/naxus.toml")
    for name in ("main.nx", "greeting-service.nx"):
        shutil.copyfile(ROOT / "examples" / name, work / "examples" / name)
    # Snapshot the toolchain dependency independently of the source checkout.
    tooling = ROOT.parent / "tooling"
    shutil.copytree(tooling / "src", work / "tooling/src")
    shutil.copyfile(tooling / "naxus.toml", work / "tooling/naxus.toml")
    (work / "naxus.workspace.toml").write_text(
        '[packages]\ncompiler="naxus-compiler"\ntooling="tooling"\n')
    sdk = work / "SDK 日本"
    (sdk / "lib").mkdir(parents=True)
    shutil.copyfile(ROOT / "target/backend/libnaxus_llvm.dylib", sdk / "lib/libnaxus_llvm.dylib")
    for folder, suffixes in (("runtime", {".h", ".c", ".S", ".mjs", ".txt"}), ("packages/@naxus", {".nx", ".c", ".toml", ".types", ".mjs"})):
        for file in (ROOT / folder).rglob("*"):
            if file.suffix in suffixes and file.is_file():
                target = sdk / file.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file, target)
    # Record the checked sources of the private archive member alongside
    # the SDK inputs. Do not install raw address operations as a public package.
    shutil.copytree(ROOT / "standard/decimal", work / "standard/decimal")
    (work / "standard/list").mkdir()
    shutil.copyfile(work / "naxus-compiler/src/standard/list-buffer.nx",
                    work / "standard/list/list-buffer.nx")
    for name in ("naxus.toml", "list-storage.nx", "memory-ffi.nx", "raw-memory.c"):
        shutil.copyfile(ROOT / "standard/list" / name, work / "standard/list" / name)
    shutil.copytree(ROOT / "standard/map", work / "standard/map")
    # Keep only the borrowed operations and the view layout in the snapshot.
    (work / "standard/text/storage").mkdir(parents=True)
    for name in ("naxus.toml", "text-ffi.nx", "string-prefix.nx",
                 "storage/string-view.nx", "storage/text-buffer.nx"):
        shutil.copyfile(ROOT / "standard/text" / name, work / "standard/text" / name)
    return sdk


def main(seed_sdk=None, stage1_check=None):
    if not __debug__:
        raise SystemExit("Enable assertions")
    assert platform.system() == "Darwin" and platform.machine() == "arm64"
    work = Path(tempfile.mkdtemp(prefix="naxus-bootstrap-")).resolve()
    print(f"Evidence: {work}", flush=True)
    sdk = snapshot(work)
    entry = work / "naxus-compiler/src/main.nx"
    invalid = work / "bad/main.nx"
    invalid.parent.mkdir()
    invalid.write_text("class App { run() { return unknown; } }")
    files = {str(p.relative_to(work)): digest(p) for p in sorted(work.rglob("*")) if p.is_file()}
    if seed_sdk:
        bootstrap = seed_sdk.resolve() / "bin/naxus-compiler"
        origin = {"local": str(seed_sdk.resolve())}
    else:
        restore = runpy.run_path(str(Path(__file__).with_name("seed.py")))["restore"]
        # The transition commit rejects workspaces nested in another workspace.
        with tempfile.TemporaryDirectory(prefix="naxus-seed-") as tmp:
            driver, origin = restore(Path(tmp).resolve())
            bootstrap = work / "stage0"
            shutil.copy2(driver, bootstrap)
            assert digest(bootstrap) == origin["workspace-seed"]["naxus"]
    initial = bootstrap
    standard = runpy.run_path(str(Path(__file__).with_name("seed.py")))["standard_seed"]
    bootstrap, origin["standard"] = standard(initial, work, sdk / "lib/libnaxus_llvm.dylib")
    profile = f'''(version 1)
(allow default)
(deny file-read* (subpath {json.dumps(str(ROOT.parent), ensure_ascii=False)}))
(deny file-read* (literal {json.dumps(str(initial), ensure_ascii=False)}))
(deny file-read* (subpath {json.dumps(str(work / "standard-source"), ensure_ascii=False)}))
(deny file-read* (literal {json.dumps(str(bootstrap), ensure_ascii=False)}))
(deny process-exec (regex #"/(cargo|rustc|rustup|syntax-dump|rust-analyzer)$"))
'''
    sandbox = ["/usr/bin/sandbox-exec", "-p", profile]
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work),
           "NAXUS_BOOTSTRAP_TRACE": "1", "LC_ALL": "C"}
    report = {"head": output("git", "rev-parse", "HEAD"), "dirty": bool(output("git", "status", "--porcelain")),
              "origin": origin, "stage0": digest(bootstrap), "os": platform.platform(), "cpu": output("sysctl", "-n", "machdep.cpu.brand_string"),
              "clang": output("/usr/bin/clang", "--version"), "ld":
              subprocess.run(["xcrun", "ld", "-v"], capture_output=True, text=True).stderr,
              "sdk": output("xcrun", "--show-sdk-path"), "sdk_version": output("xcrun", "--show-sdk-version"),
              "llvm": (ROOT / "backend/llvm/VERSION").read_text().strip(), "input": files, "profile": profile,
              "commands": [], "products": {}}

    report_lock = Lock()

    def save():
        (work / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")

    def run(*args, cwd=work, isolated=True, status=0):
        argv = list(map(str, args))
        start = time.monotonic()
        p = subprocess.run((sandbox if isolated else []) + argv, cwd=cwd, env=env if isolated else None,
                           capture_output=True, text=True, timeout=600 if "--release" in argv else 240)
        result = dict(argv=argv, cwd=str(cwd), isolated=isolated, elapsed=time.monotonic()-start,
                      code=p.returncode, stdout=p.stdout, stderr=p.stderr)
        with report_lock:
            report["commands"].append(result)
            save()
        assert p.returncode == status, (argv, p.returncode, p.stdout[:500], p.stderr[:1000])
        return p

    run("/usr/bin/true")
    forbidden = [ROOT / "Cargo.toml", initial, bootstrap]
    if origin["standard"]["source"] != "installed":
        forbidden.append(work / "standard-source/compiler/src/main.nx")
    for path in forbidden:
        blocked = run("/bin/cat", path, status=1)
        assert "Operation not permitted" in blocked.stderr
    packages = [sdk / "packages"]
    run(bootstrap, "check", invalid, *packages, isolated=False, status=1)
    for sample in ("examples/main.nx", "examples/io/main.nx"):
        run(bootstrap, "check", work / sample, *packages, isolated=False)
    assert "self-hosted" in output(bootstrap, "--version")
    run(bootstrap, "build", entry, sdk, work / "stage1", "--release", isolated=False)
    seed = work / "stage1/naxus"
    report["stage1"] = digest(seed)

    def build_profile(mode):
        # Each profile starts at the same stage 1 and owns all its outputs.
        # Within one profile the next compiler must be built by its predecessor.
        flags = ["--release"] if mode == "release" else []
        level = "2" if flags else "0"
        driver = seed
        for stage in (2, 3):
            name = f"{mode}-{stage}"
            dest = work / name
            assert not dest.exists()
            trace = run(driver, "build", entry, sdk, dest, *flags).stderr.splitlines()
            assert len(trace) == 2 and trace[0].split("\t") == [
                "llvm", str(sdk / "lib/libnaxus_llvm.dylib"), report["llvm"], str(dest / "main.ll"),
                str(dest / "main.o"), level], trace
            link = trace[1].split("\t")
            boundaries["check_link_inputs"](link)
            assert link == ["link", "/usr/bin/clang", "-O" + level, "-Wl,-reproducible",
                *(["-Wl,-dead_strip"] if flags else []), str(dest / "main.o"),
                *boundaries["compiler_sources"](sdk),
                "-o", str(dest / "naxus")], trace
            driver = dest / "naxus"
            # The pinned transition compiler may use the old bridge. Neither
            # a declaration left in the IR nor a symbol in these generations may.
            ir = (dest / "main.ll").read_bytes()
            assert b"@nx_llvm_emit(" in ir and b"@nx_llvm_check(" in ir, name
            symbols = subprocess.check_output(["/usr/bin/nm", dest / "main.o", driver])
            for old in (b"nx_bootstrap_", b"nx_daemon_main"):
                assert b"@" + old not in ir and b"_" + old not in symbols, (name, old)
            products = {key: digest(dest / key) for key in PRODUCTS}
            with report_lock:
                report["products"][name] = products
                save()
            if stage == 3:
                for key in PRODUCTS:
                    assert (dest / key).read_bytes() == (work / f"{mode}-2" / key).read_bytes(), (name, key)
            print(name, products, flush=True)
            bad = work / (name + "-bad")
            p = run(driver, "build", invalid, sdk, bad, *flags, status=1)
            assert not bad.exists() and p.stdout.splitlines() == [str(invalid), "1", "28", "未定義の変数です: unknown（class App.run()）"]
            hello = work / (name + "-hello")
            p = run(driver, "build", work / "examples/main.nx", sdk, hello, *flags)
            assert "naxus_io" not in p.stderr and "naxus_bootstrap.c" not in p.stderr
            assert run(hello / "naxus").stdout == "naxus\n"
            assert "naxus_kv.c" not in p.stderr
            kv = work / (name + "-kv")
            p = run(driver, "build", work / "examples/kv/main.nx", sdk, kv, *flags)
            assert "naxus_kv.c" in p.stderr
            assert run(kv / "naxus").stdout == "2\n"
            rows = work / (name + "-json")
            p = run(driver, "build", work / "examples/json-list/main.nx", sdk, rows, *flags)
            assert "naxus_json.c" in p.stderr and "naxus_application.c" not in p.stderr
            assert run(rows / "naxus").stdout == ""
            server = work / (name + "-http")
            p = run(driver, "build", work / "examples/http/main.nx", sdk, server, *flags)
            assert "naxus_service_http.c" in p.stderr and "naxus_service_pg.c" not in p.stderr
            before = digest(hello / "naxus")
            run(driver, "build", entry, sdk, hello, *flags, status=2)
            assert digest(hello / "naxus") == before
            app = work / (name + "-copy")
            run(driver, "build", work / "examples/io/main.nx", sdk, app, *flags)
            data = bytes(range(256)) * 33 + b"end"
            (app / "packet.bin").write_bytes(data)
            assert run(app / "naxus", cwd=app).stdout == ""
            assert (app / "copy.bin").read_bytes() == data
            if stage == 3:
                for suffix in ("-hello", "-copy", "-kv", "-json", "-http"):
                    for key in PRODUCTS:
                        assert digest(work / (name + suffix) / key) == digest(work / (mode + "-2" + suffix) / key)
    with ThreadPoolExecutor(max_workers=2) as worker:
        if stage1_check:
            references = worker.submit(stage1_check, work)
        debug = worker.submit(build_profile, "debug")
        build_profile("release")
        debug.result()
        if stage1_check:
            report["references"] = references.result()
            save()
    assert {name: digest(work / name) for name in files} == files
    assert report["stage0"] == digest(bootstrap)
    assert origin["standard"]["compiler"] == digest(initial)
    print("Stage 2 and 3 matched byte for byte in both profiles, shared cases passed")
    return work


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed-sdk", type=Path, help="bootstrap from an existing self-hosted SDK")
    main(parser.parse_args().seed_sdk)
