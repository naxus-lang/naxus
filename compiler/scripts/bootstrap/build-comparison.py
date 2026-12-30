"""Build the private Native/JS comparison driver outside the packaged SDK."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def driver(compiler, sdk, work, *, release=True):
    for project, name in (("compiler", "naxus-compiler"), ("tooling", "tooling"),
                          ("cli", "cli"), ("tools/pm", "pm")):
        shutil.copytree(ROOT / project / "src", work / name / "src")
        shutil.copy2(ROOT / project / "naxus.toml", work / name)
    (work / "naxus.workspace.toml").write_text('[packages]\ncompiler="naxus-compiler"\ntooling="tooling"\ncli="cli"\npm="pm"\n')
    shutil.copyfile(HERE / "fixtures/comparison/application-target.nx",
                    work / "tooling/src/project/application-target.nx")
    flags = ["--release"] if release else []
    subprocess.run([compiler, "build", work / "naxus-compiler/src/main.nx",
                    sdk, work / "probe", *flags], cwd=work, check=True, timeout=300)
    return work / "probe/naxus"


def build(seed, destination):
    sdk_tools = runpy.run_path(str(HERE / "test-sdk.py"))
    if destination.exists() or seed in destination.parents:
        raise ValueError("comparison output must be a new directory outside the SDK")
    with TemporaryDirectory(dir=destination.parent) as folder:
        work = Path(folder)
        sdk = shutil.copytree(seed, work / "sdk")
        binary = sdk / "bin"
        driver(seed / "bin/naxus-compiler", sdk, work)
        shutil.copyfile(seed / "bin/naxus-compiler", binary / "naxus")
        sdk_tools["build_editor"](work, sdk)
        sdk_tools["build_daemon"](work, sdk)
        for project, name in (("cli", "naxus"), ("pm", "naxus-pm")):
            out = work / (project + "-driver")
            subprocess.run([seed / "bin/naxus-compiler", "build", work / project / "src/main.nx",
                            sdk, out, "--release"], check=True, timeout=180)
            shutil.copyfile(out / "naxus", binary / name)
        shutil.copyfile(work / "probe/naxus", binary / "naxus-compiler")
        sdk_tools["checksums"](sdk)
        sdk.rename(destination)


if __name__ == "__main__":
    os.environ.pop("NAXUS_SDK", None)
    build(*(Path(arg).resolve() for arg in sys.argv[1:]))
