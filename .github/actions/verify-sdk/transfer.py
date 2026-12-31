"""Transfer only the inputs needed to check this run's packaged SDK."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import tarfile

OUT = Path("compiler/out")
EDITOR = Path("tools/lsp/editors/vscode")
SDK = OUT / "self-hosted"
# Retain the actual Release products for byte comparison. The two earlier
# compilers and the original source are also needed for the sandbox probes.
STAGE_FILES = (
    "stage0", "standard-compiler/naxus", "standard-source/compiler/src/main.nx",
    "stage1/naxus", "release-2/main.ll", "release-2/main.o", "release-2/naxus", "references.json",
)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def inputs(archive):
    version = json.loads((EDITOR / "package.json").read_text())["version"]
    extension = f"naxus-{version}.vsix"
    return (
        OUT / "seed-dist" / archive, OUT / "seed-dist" / (archive + ".sha256"),
        OUT / "dist" / (archive + ".sha256"), OUT / "dist" / extension,
        OUT / "dist" / (extension + ".sha256"), EDITOR / extension,
        OUT / "sdk-target/release/naxus",
    )


def pack(archive, bundle):
    stages = Path((SDK / "stages").read_text().strip())
    report = json.loads((stages / "report.json").read_text())
    # The command logs and temporary paths stay on the producing runner.
    fields = ("head", "origin", "stage0", "stage1", "products", "references",
              "input", "clang", "ld", "sdk_version", "llvm")
    evidence = {key: report[key] for key in fields}
    if set(evidence["products"]) != {"release-2"}:
        raise ValueError("expected a Release stage 2 candidate")
    evidence.update(archive=digest(archive), directory=stages.name)
    with TemporaryDirectory() as folder, tarfile.open(bundle, "x:gz", compresslevel=1) as output:
        metadata = Path(folder) / "report.json"
        metadata.write_text(json.dumps(evidence))
        output.add(metadata, "report.json")
        for path in inputs(archive.name):
            output.add(path, str(path), recursive=False)
        for item in STAGE_FILES:
            output.add(stages / item, item, recursive=False)
        # A fresh Cargo build on a different Mac need not have identical bytes.
        output.add("compiler/target/debug/naxus", "rust/bin/naxus", recursive=False)


def restore(archive, bundle, candidate):
    def copy(name, destination):
        item = source.getmember(name)
        if not item.isfile():
            raise ValueError(f"not a regular file: {name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with source.extractfile(item) as data, destination.open("xb") as output:
            shutil.copyfileobj(data, output)
        destination.chmod(0o755 if item.mode & 0o111 else 0o644)

    with tarfile.open(bundle, "r:gz") as source:
        report = json.load(source.extractfile("report.json"))
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        if report["head"] != head or report["archive"] != digest(archive):
            raise ValueError("SDK inputs do not match the checked out commit and archive")
        name = report["directory"]
        if not re.fullmatch(r"naxus-bootstrap-[a-zA-Z0-9_-]+", name):
            raise ValueError("unexpected stage directory")
        stages = candidate.parent / name
        stages.mkdir()
        for path in inputs(archive.name):
            copy(str(path), path)
        for item in ("report.json", "rust/bin/naxus", *STAGE_FILES):
            copy(item, stages / item)
        # The reference compiler locates packages from its executable,
        # even when compiling fixtures outside the checkout. Keep the same
        # source packages and runtime that it used in target/debug.
        for name in ("runtime", "packages"):
            directory = (Path("compiler") / name).resolve(strict=True)
            (stages / "rust" / name).symlink_to(directory, target_is_directory=True)
        shutil.copyfile(archive, OUT / "dist" / archive.name)
        # Match package-mise. The CLI launcher requires its compiler sibling.
        shutil.copytree(candidate / "bin", SDK / "bin")
        (stages / "candidate").symlink_to(candidate.resolve(), target_is_directory=True)
        with (SDK / "stages").open("x") as receipt:
            receipt.write(str(stages.resolve()) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--restore", type=Path, metavar="ARCHIVE")
    parser.add_argument("--candidate", type=Path)
    args = parser.parse_args()
    if args.restore and args.candidate:
        restore(args.restore, args.bundle, args.candidate)
    elif args.restore or args.candidate:
        parser.error("provide both the archive and the extracted SDK")
    else:
        archive, = (OUT / "dist").glob("*-macos-arm64.tar.gz")
        pack(archive, args.bundle)
