"""Run both profiles without creating executables or caches in example sources."""
import argparse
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


def exercise(compiler, compiler_project, project, profile, reference=None, part=None):
    for mode in ([profile] if profile else ("debug", "release")):
        flags = ["--release"] if mode == "release" else []
        env = reference_env(reference, bool(flags)) if reference else None
        if part in (None, "unit"):
            subprocess.run([compiler, "test", *flags], cwd=compiler_project, check=True, env=env)
        if part in (None, "compiler-spec"):
            subprocess.run([compiler, "spec", *flags], cwd=compiler_project, check=True, env=env)
        if part in (None, "project-spec"):
            subprocess.run([compiler, "spec", *flags], cwd=project, check=True)


def legacy(tmp, profile, part=None):
    old = rust_fixture(tmp / "legacy")
    (old / "lib").mkdir()
    shutil.copy2(root / "target/backend/libnaxus_llvm.dylib", old / "lib")
    reference = tmp.resolve() / "reference"
    snapshot(ALPHA, reference, "compiler/runtime")
    exercise(old / "bin/naxus", old, old / "examples/compiler-mini/self", profile, reference, part)


def workspace(tmp, profile, part=None):
    project = parser_fixture(tmp)
    compiler_project = tmp / "compiler"
    shutil.copytree(root / "src", compiler_project / "src")
    with (tmp / "naxus.workspace.toml").open("a") as manifest:
        manifest.write('compiler="compiler"\n')
    shutil.copyfile(root / "naxus.toml", compiler_project / "naxus.toml")
    shutil.copytree(root / "spec", compiler_project / "spec")
    exercise(workspace_sdk() / "bin/naxus", compiler_project, project, profile, part=part)


if __name__ == "__main__":
    fixtures = {"legacy": legacy, "workspace": workspace}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", choices=fixtures)
    parser.add_argument("--profile", choices=("debug", "release"))
    parser.add_argument("--part", choices=("unit", "compiler-spec", "project-spec"))
    args = parser.parse_args()
    for name, run in fixtures.items():
        if args.fixture is None or args.fixture == name:
            with tempfile.TemporaryDirectory() as folder:
                run(Path(folder), args.profile, args.part)
