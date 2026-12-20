"""Check the compiler boundaries and the suites actually discovered by both runners."""
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
import tempfile

from inventory import ROOT, collect, metadata


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def check_unit_files(directory):
    files = list(directory.rglob("*.rs"))
    tests = Counter(p for p in files if p.name.endswith(".test.rs"))
    links = Counter(p.parent / name for p in files
                    for name in re.findall(r'^\s*#\[path\s*=\s*"([^"]+\.test\.rs)"\]\s*(?:pub\s+)?mod\s+\w+\s*;',
                                           p.read_text(), re.M))
    require(tests == links, f"check unit test modules: {tests - links}, {links - tests}")


def check_crates(metadata):
    packages = {p["id"]: p for p in metadata["packages"]}
    edges = {n["id"]: n["dependencies"] for n in metadata["resolve"]["nodes"]}
    build = (ROOT / "build.rs").read_text()
    for package_id in metadata["workspace_members"]:
        package = packages[package_id]
        name = package["name"]
        root = Path(package["manifest_path"]).parent
        check_unit_files(root / "src")
        specs = set((root / "spec").rglob("*.spec.rs"))
        targets = Counter(Path(t["src_path"]) for t in package["targets"] if "test" in t["kind"])
        require(targets == Counter(specs),
                f"{name}: check [[test]] registrations: {Counter(specs) - targets}, {targets - Counter(specs)}")
        for file in ("Cargo.toml", "src"):
            path = (root / file).relative_to(ROOT).as_posix()
            require(f'"{path}"' in build, f"{path} missing from build.rs inputs")

        if name != "naxus-syntax" and not name.startswith("naxus-codegen-"):
            continue
        seen = set()
        pending = [package_id]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            dependency = packages[current]["name"]
            if current != package_id:
                require(dependency not in ("naxus", "naxus-lsp")
                        and not dependency.startswith("naxus-codegen-"),
                        f"forbidden dependency: {name} -> {dependency}")
            pending.extend(edges[current])
        if name == "naxus-syntax":
            require(not any(packages[i]["name"].startswith("llvm-sys") for i in seen),
                    "naxus-syntax must be usable without LLVM")


def check_grammar():
    with tempfile.TemporaryDirectory(prefix="naxus-grammar-") as temp:
        subprocess.run([
            "rustc", "--edition=2024", "--crate-type=lib", "--emit=metadata",
            "--out-dir", temp, "scripts/architecture/grammar.rs",
        ], cwd=ROOT, check=True)


def check_parser():
    project = ROOT / "examples/compiler-mini/self"
    compiler = ROOT / "target/debug/naxus"
    for command, directory, suffix in [("test", "src", ".test.nx"), ("spec", "spec", ".spec.nx")]:
        cases = json.loads(subprocess.check_output(
            [compiler, command, "--list", "--json"], cwd=project
        ))
        listed = {case["name"].split(":", 1)[0] for case in cases}
        files = {p.relative_to(project).as_posix() for p in (project / directory).rglob("*" + suffix)}
        require(files and listed == files, f"{command}: check discovery: {files ^ listed}")


if __name__ == "__main__":
    graph = metadata()
    check_crates(graph)
    inventory = collect(graph)
    print(f"{len(inventory['features'])} feature guides verified")
    check_grammar()
    check_parser()
    print("Grammar isolation, compiler dependencies, build inputs and test discovery passed")
