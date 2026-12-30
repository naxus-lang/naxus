"""Compile all examples for their declared target and verify generated products."""
import ctypes
import os
import runpy
from pathlib import Path
import tempfile
import shutil
import subprocess
from self_hosting.fixture import example_target, rust_fixture, workspace_sdk

backend = ctypes.CDLL(str(Path('target/backend/libnaxus_llvm.dylib').resolve()))
backend.nx_llvm_version_v1.restype = ctypes.c_char_p
assert backend.nx_llvm_version_v1().decode() == Path('backend/llvm/VERSION').read_text().strip()
emit = backend.nx_llvm_emit_v2
emit.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
emit.restype = ctypes.c_int


def check_examples(root, compiler, work, *, legacy=False):
    work.mkdir()
    native = js = negative = 0
    comparison = None
    examples = root / "examples"
    invalid = examples / "di-scopes/invalid/main.nx"
    assert invalid.is_file()
    for main in sorted(examples.rglob("main.nx")):
        if main == invalid:
            p = subprocess.run([compiler, "compile", main, "-o", work / "invalid.ll"],
                               text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            expected = "DI スコープ違反: AuditService (アプリ共有) → RequestCache (HttpRequestScope)"
            assert p.returncode == 1 and expected in p.stdout and not (work / "invalid.ll").exists(), p
            negative += 1
            continue
        if example_target(main, examples) == "js":
            if comparison is None:
                sdk = workspace_sdk()
                driver = runpy.run_path(str(root / "scripts/bootstrap/build-comparison.py"))["driver"]
                comparison = driver(compiler, sdk, work / "comparison")
            project = work / f"js-{js}"
            shutil.copytree(main.parent, project, ignore=shutil.ignore_patterns("out", ".naxus"))
            for mode in ("debug", "release"):
                subprocess.run([comparison, "build", *(["--release"] if mode == "release" else [])],
                               cwd=project, env=dict(os.environ, NAXUS_SDK=str(sdk)), check=True)
                module = project / "out" / mode / "main.mjs"
                assert module.stat().st_size > 0
                subprocess.run(["node", "--check", module], check=True)
            js += 1
            continue
        ir = work / f"{native}.ll"
        subprocess.run([compiler, "compile", main, "-o", ir], check=True)
        subprocess.run(["llvm-as", ir, "-o", "/dev/null"], check=True)
        for release in (0, 2):
            obj = work / f"{native}-{release}.o"
            if emit(os.fsencode(ir), os.fsencode(obj), release):
                raise SystemExit(f"LLVM object generation failed: {main}, release={release}")
            with obj.open("rb") as stream:
                # Mach-O 64, little endian, CPU_TYPE_ARM64
                if stream.read(8) != bytes.fromhex("cffaedfe 0c000001"):
                    raise SystemExit(f"Unexpected object header: {main}")
        native += 1
    assert native and negative == 1 and (legacy or js)
    print(compiler, f"LLVM O0/O2: {native}, JS Debug/Release: {js}, negative DI: {negative}")


with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp).resolve()
    old = rust_fixture(base / "legacy")
    check_examples(old, old / "bin/naxus", base / "rust-out", legacy=True)
    check_examples(Path.cwd(), workspace_sdk() / "bin/naxus-compiler", base / "sdk-out")
