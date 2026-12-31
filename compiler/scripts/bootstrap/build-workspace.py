"""Build the macOS development tools using an existing self-hosted SDK."""
import argparse
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[3]
COMPILER = ROOT / "compiler"
SDK = runpy.run_path(str(Path(__file__).with_name("test-sdk.py")))


def prepare_desktop_core(work, sdk):
    # NativeSignatures distributes modules importing external .nx sources
    # as source. Assemble the private, statically linked module from local
    # sources, including the exact same delivery policy as the SDK.
    source = COMPILER / "desktop-core"
    project = work / "desktop-core"
    shutil.copytree(source / "src", project / "src")
    shutil.copy2(source / "naxus.toml.in", project / "naxus.toml")
    policy = sdk / "packages/@naxus/reactive/reactive-policy.nx"
    shutil.copy2(policy, project / "src" / policy.name)
    return project


def build_desktop(work, sdk, runtime):
    # Private AppKit adapter for the local macOS development SDK.
    project = prepare_desktop_core(work, sdk)
    for opt, suffix in ((0, "_debug"), (2, "")):
        flags = ["--release"] if opt else []
        subprocess.run([sdk / "bin/naxus", "build", *flags], cwd=project,
                       env={**os.environ, "NAXUS_SDK": str(sdk)}, check=True)
        module = project / "out" / ("release" if opt else "debug") / "desktop-core.nxi.o"
        if not module.is_file():
            raise RuntimeError(f"Desktop requires a compiled Native module: {module}")
        # Use the prefix emitted by NativeModule. Never reproduce or strip
        # the package fingerprint, and never rewrite the emitted IR.
        symbols = subprocess.check_output(["/usr/bin/nm", "-gUj", module], text=True)
        prefix, = set(re.findall(r"^_(nxlib_[0-9a-f]{64}_)", symbols, re.MULTILINE))
        binding = work / "desktop-core.o"
        subprocess.run(["/usr/bin/clang", "-fobjc-arc", "-fmodules",
                        f"-fmodules-cache-path={work / 'modules'}", f"-O{opt}",
                        f'-DNX_UI_PREFIX="{prefix}"', "-include", runtime / "naxus_macos_core.h",
                        "-x", "objective-c", "-c", "/dev/null", "-o", binding], check=True)
        required = subprocess.check_output(["/usr/bin/nm", "-uj", binding], text=True)
        imports = {name for name in required.splitlines() if name.startswith("_nxlib_")}
        missing = imports.difference(symbols.splitlines())
        if not imports or missing:
            raise RuntimeError(f"Desktop module bindings do not match Native exports: {sorted(missing)}")
        objects = [module, binding]
        for unit in ("desktop", "desktop_requests", "desktop_panels", "directory", "desktop_directory", "platform_macos", "graphics_macos",
                     "document/bridge", "document/window", "document/directory",
                     "document/folder", "document/rows", "document/dock"):
            obj = work / (unit.replace("/", "_") + ".o")
            source = unit if "/" in unit else "naxus_" + unit
            subprocess.run(["/usr/bin/clang", "-fobjc-arc", "-fmodules",
                            f"-fmodules-cache-path={work / 'modules'}", f"-O{opt}",
                            "-c", runtime / f"{source}.m", "-o", obj], check=True)
            objects.append(obj)
        # Preserve the single Desktop archive input. ld selects only the
        # referenced members of the matching SDK runtime, including lists.
        subprocess.run(["/usr/bin/libtool", "-static", "-o", sdk / f"lib/libnaxus_desktop{suffix}.a",
                        *objects, sdk / f"lib/libnaxus_core{suffix}.a"], check=True,
                       env={**os.environ, "ZERO_AR_DATE": "1"})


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
        # Stage 1 uses the source SDK, just like the isolated stage test.
        standard = runpy.run_path(str(Path(__file__).with_name("seed.py")))["standard_seed"]
        compiler, _ = standard(compiler, work, seed / "lib/libnaxus_llvm.dylib")
        shutil.copytree(seed, sdk, ignore=shutil.ignore_patterns(
            "runtime", "packages", "SHA256SUMS", "naxus-syntax", "migrate", "libnaxus_*.a", "naxus_bootstrap*.o", "naxus-nx"))
        for name in ("runtime", "packages"):
            shutil.copytree(COMPILER / name, sdk / name, dirs_exist_ok=True)
        binary = sdk / "bin"
        shutil.copy2(server, binary / "naxus-lsp")
        shutil.copy2(ROOT / "tools/lsp/LICENSE", sdk / "licenses/LICENSE-LSP")
        subprocess.run([compiler, "build", COMPILER / "src/main.nx", sdk, work / "stage", "--release"], check=True)
        shutil.copy2(work / "stage/naxus", binary / "naxus")
        (work / "naxus-compiler").symlink_to(COMPILER, target_is_directory=True)
        SDK["build_archives"](sdk, binary / "naxus")
        SDK["build_editor"](work, sdk)
        SDK["build_daemon"](work, sdk)
        SDK["build_tools"](sdk)
        SDK["build_package_syntax"](work, sdk)
        build_desktop(work, sdk, sdk / "runtime")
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
