"""Run both profiles without creating executables or caches in example sources."""
from pathlib import Path
import shutil
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
compiler = root / "target/debug/naxus"
source = root / "examples/compiler-mini/self"
with tempfile.TemporaryDirectory() as tmp:
    project = Path(tmp) / "self"
    shutil.copytree(source, project, ignore=shutil.ignore_patterns("out", ".naxus"))
    for flags in ([], ["--release"]):
        subprocess.run([compiler, "test", "--all", *flags], cwd=project, check=True)
