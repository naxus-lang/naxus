"""Check the compiler boundaries and the suites actually discovered by both runners."""
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from self_hosting.fixture import parser_fixture, rust_fixture, workspace_sdk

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
    build = (ROOT / "rust-compiler/build.rs").read_text()
    for package_id in metadata["workspace_members"]:
        package = packages[package_id]
        name = package["name"]
        root = Path(package["manifest_path"]).parent
        check_unit_files(root / "src")
        specs = set((root / "tests").rglob("*.spec.rs"))
        targets = Counter(Path(t["src_path"]) for t in package["targets"] if "test" in t["kind"])
        require(targets == Counter(specs),
                f"{name}: check [[test]] registrations: {Counter(specs) - targets}, {targets - Counter(specs)}")
        for file in ("Cargo.toml", "src"):
            path = (root / file).relative_to(ROOT / "rust-compiler").as_posix()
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


def check_self_dependencies():
    source = ROOT / "src"
    edges = {}
    tooling = ROOT.parent / "tooling/src"
    # Follow the declared workspace edge through tooling as well. A bare
    # module import must not allow relative paths across package boundaries.
    for package in (source, ROOT.parent / "tools/pm/src", tooling):
        manifest = (package.parent / "naxus.toml").read_text()
        imports_tooling = re.search(r"""(?m)^tooling\s*=\s*['"]workspace:tooling['"]""", manifest)
        for file in package.rglob("*.nx"):
            edges[file] = set()
            layer = file.relative_to(package).parts[0]
            for target in re.findall(r"""^\s*import\s+[^;]*?\bfrom\s*['"]([^'"]+)""", file.read_text(), re.M):
                if target.startswith("@naxus/"):
                    continue
                if target == "tooling" and package != tooling and imports_tooling:
                    edges[file].add(tooling / "main.nx")
                    continue
                path = (file.parent / target).resolve()
                require(path.is_relative_to(package) and path.is_file(), f"{file}: external source {target}")
                edges[file].add(path)
                dep = path.relative_to(package).parts[0]
                if layer in ("syntax", "source", "semantic", "analysis", "ir", "diagnostic"):
                    require(dep not in ("cli", "driver", "codegen", "native"),
                            f"{file}: analysis depends on {dep}")
                if layer == "semantic":
                    require(path.name not in ("parser.nx", "lexer.nx"),
                            f"{file}: reuse the syntax tree owned by SourceGraph")
    seen = set()
    pending = [source / "codegen/js/js-build.nx", source / "codegen/js/js-emitter.nx"]
    while pending:
        file = pending.pop()
        if file in seen:
            continue
        seen.add(file)
        for target in edges[file]:
            require(not target.is_relative_to(source / "codegen/llvm"),
                    f"JS depends on LLVM through {file} -> {target}")
            pending.append(target)
    backend = (source / "native/llvm/llvm-backend.nx").read_text()
    version = (ROOT / "backend/llvm/VERSION").read_text().strip()
    require(f'"{version}"' in backend, "Naxus SDK LLVM version mismatch")


def check_parser():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        check_discovery(workspace_sdk() / "bin/naxus", ROOT, parser_fixture(work))
        old = rust_fixture(work / "legacy")
        check_discovery(old / "bin/naxus", old, old / "examples/compiler-mini/self")


def check_discovery(compiler, project, example):
    for project_root, command, directory, suffix in [
        (project, "test", "src", ".test.nx"),
        (project, "spec", "spec", ".spec.nx"),
        (example, "spec", "spec", ".spec.nx"),
    ]:
        cases = json.loads(subprocess.check_output(
            [compiler, command, "--list", "--json"], cwd=project_root
        ))
        listed = {case["name"].split(":", 1)[0] for case in cases}
        files = {p.relative_to(project_root).as_posix() for p in (project_root / directory).rglob("*" + suffix)}
        print(f"{project_root.name} {command}: {len(cases)} cases in {len(listed)} files")
        require(files and listed == files, f"{project_root} {command}: check discovery: {files ^ listed}")


if __name__ == "__main__":
    graph = metadata()
    check_crates(graph)
    inventory = collect(graph)
    print(f"{len(inventory['features'])} feature guides verified")
    check_grammar()
    check_self_dependencies()
    check_parser()
    print("Grammar isolation, compiler dependencies, build inputs and test discovery passed")
