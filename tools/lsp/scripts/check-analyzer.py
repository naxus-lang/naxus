"""Enforce the SDK boundary at build time and again after installation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory

LSP = Path(__file__).resolve().parents[1]
LEGACY = re.compile(r'\b(?:naxus[_-]syntax|resolve_main_nx|main_nx_in_workspace|find_project_root|'
                    r'analyze_project|analyze_suite|analyze_source_text|source_completions|'
                    r'load_program|editor::query|Parser::\w+_completion)\b')


def structure(root, packages):
    for package in packages:
        if package["name"] == "naxus-syntax" or (
                package["source"] is None and package["name"] != "naxus-lsp"):
            raise ValueError(f'LSP must not depend on the compiler: {package["name"]}')
    for path in [root/"Cargo.toml", root/"Cargo.lock", *root.rglob("*.rs"),
                 *root.joinpath("scripts").glob("*.py")]:
        if "target" in path.relative_to(root).parts or path.name == "check-analyzer.py":
            continue
        source = path.read_text()
        if path.suffix == ".rs" and any(pattern in source for pattern in
                                        ("@Available", "naxus-editor-v1", "workspace_folders")):
            raise ValueError(f"SDK-only language or entry handling in {path}")
        match = LEGACY.search(source)
        if match:
            raise ValueError(f"legacy analysis in {path}: {match.group()}")


def validate(sdk):
    for name in ("naxus", "naxus-compiler", "naxus-lsp", "naxus-editor", "naxus-daemon"):
        binary = sdk/"bin"/name
        if binary.is_symlink() or not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError(f"missing executable in SDK: {binary}")
    for tool, version in [("naxus-editor", "v2"), ("naxus-daemon", "v1")]:
        digest = hashlib.sha256((sdk/"bin"/tool).read_bytes()).hexdigest()
        marker = sdk/"lib"/f"{tool}-{version}"
        if not marker.is_file() or marker.is_symlink() or marker.read_text().strip() != digest:
            raise ValueError(f"missing or stale SDK marker: {marker}")


def rejects(action, *args):
    try:
        action(*args)
    except ValueError:
        return
    raise AssertionError(f"{action.__name__} accepted a broken SDK or dependency")


def negative(sdk, root):
    from lsp_client import session
    # The installed server must reject an incomplete bundle even with a
    # working editor from another SDK on PATH and in the development variable.
    broken = root/"broken"
    (broken/"bin").mkdir(parents=True)
    (broken/"lib").mkdir()
    for name in ("naxus", "naxus-lsp", "naxus-compiler", "naxus-daemon"):
        shutil.copy2(sdk/"bin"/name, broken/"bin"/name)
    for name in ("naxus-editor-v2", "naxus-daemon-v1"):
        shutil.copy2(sdk/"lib"/name, broken/"lib"/name)
    env = dict(os.environ, NAXUS_ANALYZER=str(sdk/"bin/naxus-editor"),
               PATH=str(sdk/"bin")+os.pathsep+os.environ["PATH"])
    editor = broken/"bin/naxus-editor"
    for missing in ("editor", "marker"):
        rejects(validate, broken)
        for mode in ("off", "fresh", "reuse"):
            with session(broken/"bin/naxus-lsp", root, missing=True,
                         env=dict(env, NAXUS_DAEMON=mode)) as error:
                assert "naxus-editor" in error["message"], error
        if missing == "editor":
            shutil.copy2(sdk/"bin/naxus-editor", editor)
            validate(broken)
            # Removing the editor after initialization must also fail
            # explicitly. Neither navigation nor diagnostics may switch SDKs.
            document = root/"main.nx"
            document.write_text("class App { run() { return 0.0; } }")
            with session(broken/"bin/naxus-lsp", root, env=env) as client:
                editor.rename(broken/"disabled")
                issues = client.update(document, opening=True)
                assert len(issues) == 1 and "Naxus analyzer:" in issues[0]["message"], issues
                error = client.send("textDocument/definition",
                                    dict(textDocument=dict(uri=document.as_uri()),
                                         position=dict(line=0, character=7)), True, True)
                assert "Naxus analyzer:" in error["message"], error
                (broken/"disabled").rename(editor)
            (broken/"lib/naxus-editor-v2").unlink()
    (broken/"lib/naxus-editor-v2").write_text("0"*64)
    rejects(validate, broken)


def main():
    from lsp_client import session
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--seed", type=Path)
    args = parser.parse_args()
    signal.alarm(90)
    if args.sdk or args.seed:
        # Installation checks run with a minimal PATH, without Cargo.
        structure(LSP, [])
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        if args.seed:
            with session(args.seed.resolve()/"bin/naxus-lsp", root, missing=True):
                print("Rust seed explicitly reports missing SDK editor")
        elif args.sdk:
            sdk = args.sdk.resolve()
            validate(sdk)
            negative(sdk, root)
            print("SDK editor, daemon hashes and missing analyzer checks OK")
        else:
            packages = json.loads(subprocess.check_output(
                ["cargo", "metadata", "--locked", "--format-version", "1",
                 "--filter-platform", "aarch64-apple-darwin"], cwd=LSP))["packages"]
            structure(LSP, packages)
            rejects(structure, LSP, packages + [dict(name="naxus-syntax", source=None)])
            for name in ("Cargo.toml", "Cargo.lock"):
                shutil.copyfile(LSP/name, root/name)
            (root/"scripts").mkdir()
            for path, text in [("legacy.rs", "fn resolve_main_nx() {}"),
                               ("legacy.rs", 'let name = "@Available";'),
                               ("legacy.rs", 'let roots = params.workspace_folders;'),
                               ("scripts/test.py", "analyze_project(main)")]:
                (root/path).write_text(text)
                rejects(structure, root, packages)
                (root/path).unlink()
            print("LSP dependencies, production and test sources, negative controls OK")


if __name__ == "__main__":
    main()
