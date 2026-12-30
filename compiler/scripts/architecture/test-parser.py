"""Run both profiles without creating executables or caches in example sources."""
from pathlib import Path
import os
import shlex
import shutil
import subprocess
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bootstrap.seed import ALPHA, snapshot
from self_hosting.fixture import parser_fixture, rust_fixture, workspace_sdk

root = Path(__file__).resolve().parents[2]


def reference_env(work, release):
    # The fixed alpha.2 tests build the original compiler itself (including
    # its CLI for spec). Keep its private ABI out of the Rust link plan, the
    # example, and every current SDK. Let the linker extract it only when
    # referenced, from a temporary archive outside either SDK.
    cc = [os.environ["CC"]] if os.environ.get("CC") else ["xcrun", "--sdk", "macosx", "clang"]
    unit = work / "compiler/runtime/naxus_bootstrap.c"
    obj = work / "reference.o"
    lib = work / "reference.a"
    flags = ["-O2"] if release else ["-O0", "-g"]
    subprocess.run([*cc, *flags, "-c", unit, "-o", obj], check=True)
    subprocess.run(["ar", "rcs", lib, obj], check=True)
    wrapper = work / "cc"
    wrapper.write_text(f'#!/bin/sh\nexec {shlex.join(cc)} "$@" {shlex.quote(str(lib))}\n')
    wrapper.chmod(0o700)
    return dict(os.environ, CC=str(wrapper))


def exercise(compiler, compiler_project, project, reference=None):
    for flags in ([], ["--release"]):
        env = reference_env(reference, bool(flags)) if reference else None
        subprocess.run([compiler, "test", *flags], cwd=compiler_project, check=True, env=env)
        subprocess.run([compiler, "spec", *flags], cwd=compiler_project, check=True, env=env)
        subprocess.run([compiler, "spec", *flags], cwd=project, check=True)


with tempfile.TemporaryDirectory() as tmp:
    old = rust_fixture(Path(tmp) / "legacy")
    (old / "lib").mkdir()
    shutil.copy2(root / "target/backend/libnaxus_llvm.dylib", old / "lib")
    reference = Path(tmp).resolve() / "reference"
    snapshot(ALPHA, reference, "compiler/runtime")
    exercise(old / "bin/naxus", old, old / "examples/compiler-mini/self", reference)

with tempfile.TemporaryDirectory() as tmp:
    project = parser_fixture(Path(tmp))
    compiler_project = Path(tmp) / "compiler"
    shutil.copytree(root / "src", compiler_project / "src")
    with (Path(tmp) / "naxus.workspace.toml").open("a") as workspace:
        workspace.write('compiler="compiler"\n')
    shutil.copyfile(root / "naxus.toml", compiler_project / "naxus.toml")
    shutil.copytree(root / "spec", compiler_project / "spec")
    exercise(workspace_sdk() / "bin/naxus", compiler_project, project)
