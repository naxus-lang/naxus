"""Run both profiles without creating executables or caches in example sources."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from self_hosting.fixture import parser_fixture, rust_fixture, workspace_sdk

root = Path(__file__).resolve().parents[2]


def exercise(compiler, compiler_project, project):
    for flags in ([], ["--release"]):
        subprocess.run([compiler, "test", *flags], cwd=compiler_project, check=True)
        for app in (compiler_project, project):
            subprocess.run([compiler, "spec", *flags], cwd=app, check=True)


with tempfile.TemporaryDirectory() as tmp:
    old = rust_fixture(Path(tmp) / "legacy")
    (old / "lib").mkdir()
    shutil.copy2(root / "target/backend/libnaxus_llvm.dylib", old / "lib")
    exercise(old / "bin/naxus", old, old / "examples/compiler-mini/self")

with tempfile.TemporaryDirectory() as tmp:
    project = parser_fixture(Path(tmp))
    compiler_project = Path(tmp) / "compiler"
    shutil.copytree(root / "src", compiler_project / "src")
    with (Path(tmp) / "naxus.workspace.toml").open("a") as workspace:
        workspace.write('compiler="compiler"\n')
    shutil.copyfile(root / "naxus.toml", compiler_project / "naxus.toml")
    shutil.copytree(root / "spec", compiler_project / "spec")
    exercise(workspace_sdk() / "bin/naxus", compiler_project, project)
