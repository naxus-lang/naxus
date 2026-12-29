"""Prepare isolated Rust-era projects and select the verified workspace SDK."""
from pathlib import Path
import os
import re
import subprocess
import shutil

ROOT = Path(__file__).resolve().parents[2]


def parser_fixture(work):
    project = work / "example"
    ignore = shutil.ignore_patterns("out", ".naxus")
    shutil.copytree(ROOT / "examples/compiler-mini/self", project, ignore=ignore)
    (project / "naxus.toml.in").rename(project / "naxus.toml")
    shutil.copytree(ROOT / "src/syntax", project / "src/syntax")
    entry = project / "src/main.nx"
    entry.write_text(entry.read_text().replace("../../../../src/syntax/", "./syntax/"))
    shutil.copytree(ROOT.parent / "tooling", work / "tooling", ignore=ignore)
    (work / "naxus.workspace.toml").write_text('[packages]\ntooling="tooling"\ncompiler-mini="example"\n')
    return project


def workspace_sdk():
    configured = os.environ.get("NAXUS_VERIFY_SDK")
    if configured:
        sdk = Path(configured).resolve()
    else:
        record = ROOT / "out/self-hosted/stages"
        if not record.is_file():
            raise SystemExit("Run mise run package-mise or set NAXUS_VERIFY_SDK to a self-hosted SDK")
        sdk = Path(record.read_text().strip()) / "candidate"
    for tool in ("naxus", "naxus-compiler"):
        exe = sdk / "bin" / tool
        if not exe.is_file() or "self-hosted" not in subprocess.check_output([exe, "--version"], text=True):
            raise SystemExit(f"Expected a self-hosted SDK: {exe}")
    return sdk


def rust_fixture(work):
    """Compile the pinned workspace with a matching Rust driver and runtime."""
    from bootstrap.seed import ALPHA, snapshot

    snapshot(ALPHA, work, "compiler/src", "compiler/spec", "compiler/examples", "compiler/naxus.toml",
             "compiler/packages")
    # Rust source discovery returns physical paths, including /private/var
    # when macOS gives Python a temporary directory under /var.
    root = (work / "compiler").resolve(strict=True)
    # The current driver selects runtime translation units by name. Alpha's
    # monolithic I/O unit predates the separate encoding providers.
    shutil.copytree(ROOT / "runtime", root / "runtime")
    (root / "bin").mkdir()
    shutil.copy2(ROOT / "target/debug/naxus", root / "bin/naxus")
    return root


def example_target(source, examples):
    # Only the root scalar selects a target. [target.js] is a source directory.
    for folder in source.parents:
        manifest = folder / "naxus.toml"
        if manifest.is_file():
            target = None
            for line in manifest.read_text().splitlines():
                if line.lstrip().startswith("["):
                    break
                key, _, value = line.partition("=")
                if key.strip() not in ("target", "'target'", '"target"'):
                    continue
                match = re.fullmatch(r"""\s*(['"])(native|js)\1\s*(?:#.*)?""", value)
                if target or not match:
                    raise ValueError(f"{manifest}: invalid target: {line}")
                target = match[2]
            return target or "native"
        if folder == examples:
            break
    return "native"
