"""Run both profiles without creating executables or caches in example sources."""
from pathlib import Path
import shutil
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
compiler = root / "target/debug/naxus"
source = root / "examples/compiler-mini/self"
with tempfile.TemporaryDirectory() as tmp:
    project = Path(tmp) / "examples/compiler-mini/self"
    shutil.copytree(root / "naxus-compiler/src", Path(tmp) / "naxus-compiler/src")
    shutil.copytree(source, project, ignore=shutil.ignore_patterns("out", ".naxus"))
    compiler_project = Path(tmp) / "naxus-compiler"
    shutil.copyfile(root / "naxus-compiler/naxus.toml", compiler_project / "naxus.toml")
    shutil.copytree(root / "naxus-compiler/spec", compiler_project / "spec")
    for flags in ([], ["--release"]):
        subprocess.run([compiler, "test", *flags], cwd=compiler_project, check=True)
        for app in (compiler_project, project):
            subprocess.run([compiler, "spec", *flags], cwd=app, check=True)
