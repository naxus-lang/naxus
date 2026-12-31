"""Reuse only fixed toolchain products in the main push job's private workspace."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil


def hashes(folder, names):
    return {name: sha256((folder / name).read_bytes()).hexdigest() for name in names}


def cached_build(label, inputs, destination, outputs, build):
    root = os.environ.get("NAXUS_CI_TOOLCHAIN")
    if not root:
        build()
        return
    folder = Path(root) / label
    if folder.is_symlink():
        raise ValueError(f"Unexpected link in toolchain cache: {label}")
    manifest = folder / "manifest.json"
    # The cache path includes the environment and toolchain fingerprint.
    # Also bind each stage to its actual predecessor and all product bytes.
    identity = {"key": Path(root).name, "inputs": inputs}
    if manifest.is_file() and not manifest.is_symlink():
        try:
            recorded = json.loads(manifest.read_bytes())
            valid = all((folder / n).is_file() and not (folder / n).is_symlink() for n in outputs)
            match = valid and recorded == {**identity, "outputs": hashes(folder, outputs)}
        except (ValueError, OSError):
            match = False
        if match:
            destination.mkdir(exist_ok=True)
            for name in outputs:
                shutil.copy2(folder / name, destination / name)
            print(f"Reused verified {label}", flush=True)
            return
        print(f"Rebuilding {label} after a cache mismatch", flush=True)
    build()
    # Publish only after a complete, successful build, never a partial set.
    folder.mkdir(parents=True, exist_ok=True)
    for name in (*outputs, manifest.name):
        if (folder / name).is_symlink():
            raise ValueError(f"Unexpected link in toolchain cache: {name}")
    record = {**identity, "outputs": hashes(destination, outputs)}
    for name in outputs:
        shutil.copy2(destination / name, folder / name)
    manifest.write_text(json.dumps(record, sort_keys=True))
