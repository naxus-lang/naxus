"""Build the macOS development tools using an existing self-hosted SDK."""
import argparse
from pathlib import Path
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[3]
COMPILER = ROOT / "compiler"
SDK = runpy.run_path(str(Path(__file__).with_name("test-sdk.py")))


def build_desktop(work, sdk, runtime):
    # Private AppKit adapter for the local macOS development SDK.
    for opt, suffix in ((0, "_debug"), (2, "")):
        objects = []
        for unit in ("desktop", "platform_macos", "graphics_macos",
                     "document/bridge", "document/window", "document/directory",
                     "document/folder", "document/rows", "document/dock"):
            obj = work / (unit.replace("/", "_") + ".o")
            source = unit if "/" in unit else "naxus_" + unit
            subprocess.run(["/usr/bin/clang", "-fobjc-arc", "-fmodules",
                            f"-fmodules-cache-path={work / 'modules'}", f"-O{opt}",
                            "-c", runtime / f"{source}.m", "-o", obj], check=True)
            objects.append(obj)
        subprocess.run(["/usr/bin/ar", "rcs", sdk / f"lib/libnaxus_desktop{suffix}.a",
                        *objects], check=True)


def build(seed, destination, server):
    seed = seed.resolve()
    destination = destination.resolve()
    compiler = seed / "bin/naxus-compiler"
    if not compiler.exists():
        compiler = seed / "bin/naxus-nx"
    assert "self-hosted" in subprocess.check_output([compiler, "--version"], text=True)
    if destination.exists() or seed in destination.parents:
        raise ValueError("choose a new output directory outside the seed SDK")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as folder:
        work = Path(folder)
        sdk = work / "sdk"
        shutil.copytree(seed, sdk, ignore=shutil.ignore_patterns("runtime", "packages", "SHA256SUMS", "naxus-syntax"))
        for name in ("runtime", "packages"):
            shutil.copytree(COMPILER / name, sdk / name, dirs_exist_ok=True)
        SDK["build_archives"](sdk)
        build_desktop(work, sdk, sdk / "runtime")
        binary = sdk / "bin"
        shutil.copy2(server, binary / "naxus-lsp")
        shutil.copy2(ROOT / "tools/lsp/LICENSE", sdk / "licenses/LICENSE-LSP")
        subprocess.run([compiler, "build", COMPILER / "src/main.nx", sdk, work / "stage", "--release"], check=True)
        shutil.copy2(work / "stage/naxus", binary / "naxus")
        (work / "naxus-compiler").symlink_to(COMPILER, target_is_directory=True)
        SDK["build_editor"](work, sdk)
        SDK["build_daemon"](work, sdk)
        SDK["build_tools"](sdk)
        SDK["build_package_syntax"](work, sdk)
        shutil.copytree(COMPILER / "templates", sdk / "templates", dirs_exist_ok=True)
        SDK["checksums"](sdk)
        sdk.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--server", type=Path, default=ROOT / "tools/lsp/target/release/naxus-lsp")
    args = parser.parse_args()
    build(args.seed, args.destination, args.server)
