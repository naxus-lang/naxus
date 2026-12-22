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
    shutil.copytree(root / "src", Path(tmp) / "src")
    shutil.copytree(source, project, ignore=shutil.ignore_patterns("out", ".naxus"))
    compiler_project = Path(tmp)
    shutil.copyfile(root / "naxus.toml", compiler_project / "naxus.toml")
    shutil.copytree(root / "spec", compiler_project / "spec")
    for flags in ([], ["--release"]):
        subprocess.run([compiler, "test", *flags], cwd=compiler_project, check=True)
        for app in (compiler_project, project):
            subprocess.run([compiler, "spec", *flags], cwd=app, check=True)
