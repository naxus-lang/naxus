"""Check workspace loading against the SDK and Rust-era loading against syntax-dump."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.bootstrap.channel_close import check_channels
from scripts.bootstrap.channel_cancellation import check_cancellation
from scripts.bootstrap.worker_capture import check_capture
from scripts.bootstrap.seed import ALPHA, snapshot
from scripts.self_hosting.fixture import workspace_sdk

STAGE0 = ROOT / "target/debug/naxus"
ORACLE = ROOT / "target/debug/examples/syntax-dump"
ENTRIES = ("src/main.nx", "examples/compiler-mini/self/src/main.nx")


def run(*args, status=0, timeout=60):
    p = subprocess.run(args, cwd=ROOT, text=True, capture_output=True, timeout=timeout)
    assert p.returncode == status, (args, p.returncode, p.stdout, p.stderr)
    return p.stdout.splitlines()


def compare(binary, entry, sdk=None):
    expected = (run(sdk, "sources", entry, ROOT / "packages") if sdk else run(ORACLE, "--sources", entry))
    actual = run(binary, "sources", entry, ROOT / "packages")
    assert sorted(actual) == sorted(expected) and len(set(actual)) == len(actual)
    lines = run(binary, "imports", entry, ROOT / "packages")
    assert len(lines) % 9 == 0
    if sdk:
        assert lines == run(sdk, "imports", entry, ROOT / "packages")
    bindings = []
    targets = set()
    for i in range(0, len(lines), 9):
        origin, path, name, start, end, target, resolved, a, b = lines[i:i+9]
        assert origin in actual and target in actual
        targets.add(target)
        bindings.append([origin, path, name, target])
        span = Path(origin).read_text()[int(start):int(end)]
        assert span == name if name != "*" else span[1:-1] == path
        assert Path(target).read_text()[int(a):int(b)] == resolved
        assert name in ("*", resolved)
    if not sdk:
        expected_edges = run(ORACLE, "--imports", entry)
        assert len(expected_edges) % 4 == 0
        assert sorted(bindings) == sorted(expected_edges[i:i+4] for i in range(0, len(expected_edges), 4))
    roots = {str(entry.resolve())}
    if sdk:
        # Workspace imports bind to declarations re-exported by entry files.
        roots.update(str(p.resolve()) for p in (ROOT.parent / "tooling/src/main.nx",
                                               ROOT / "packages/@naxus/app/main.nx"))
        if entry.resolve() == ROOT / ENTRIES[0]:
            package = ROOT / "packages/@naxus/json"
            roots.add(str(package / "main.nx"))
            decoder = str(ROOT / "src/codegen/llvm/json-decoder.nx")
            assert sorted((name, target) for origin, path, name, target in bindings
                          if origin == decoder and path == "@naxus/json") == [
                ("JsonInteger", str(package / "json-integer.nx")),
                ("JsonIntegerResult", str(package / "json-integer-result.nx")),
            ]
            reactive = ROOT / "packages/@naxus/reactive"
            roots.add(str(reactive / "main.nx"))
            options = str(ROOT / "src/semantic/body/concurrency/stream-options.nx")
            assert [(name, target) for origin, path, name, target in bindings
                    if origin == options and path == "@naxus/reactive"] == [
                ("ReactivePolicy", str(reactive / "reactive-policy.nx")),
            ]
    assert set(actual) - targets == roots
    return len(actual), len(lines) // 9


def fixtures(binary, root):
    main = root / "main.nx"
    sub = root / "sub"
    sub.mkdir()
    (sub / "unit.nx").write_text("class Unit {}")
    (sub / "bad.test.nx").write_text("invalid")
    (sub / "bad.spec.nx").write_text("invalid")
    app = "class App { run() { return 0.0; } }"
    imp = "import { Unit } from './sub/unit.nx'; "
    main.write_text("// 猫𠮷\n" + imp + "import { Unit } from './alias.nx'; " + app)
    (root / "alias.nx").symlink_to(sub / "unit.nx")
    run(STAGE0, "check", main)
    assert compare(binary, main) == (2, 2)
    main.write_text("import * from './sub'; " + app)
    run(STAGE0, "check", main)
    assert compare(binary, main) == (2, 1)
    # Repeated alias imports must not shift the ids of later files. Each
    # receiver also needs the checked variants of the same imported enum.
    (root / "filter.nx").write_text("enum Filter { All; Title(string); }")
    (root / "shared.nx").symlink_to(root / "filter.nx")
    imports = []
    for name, path in (("First", "filter"), ("Second", "shared"), ("Third", "shared")):
        file = name.lower() + ".nx"
        (sub / file).write_text(
            f"import {{ Filter }} from '../{path}.nx'; "
            f"class {name} {{ "
            'label(): string { return this.describe(Filter.Title("Naxus")); } '
            "describe(value: Filter): string { match (value) { "
            '.All => { return "all"; } .Title(text) => { return text; } } } }'
        )
        imports.append(f"import {{ {name} }} from './sub/{file}';")
    main.write_text("\n".join(imports) + """
class App {
  constructor(private a: First, private b: Second, private c: Third) {}
  run() { console.log(this.a.label(), this.b.label(), this.c.label()); return 0.0; }
}
""")
    run(STAGE0, "check", main)
    run(binary, "check", main)
    assert compare(binary, main) == (5, 6)
    (root / "wrong.nx").write_text("class Other {}")
    cases = [
        ("import { Other } from './wrong.nx'; ", "expected"),
        ("import { Lost } from './lost.nx'; ", "missing"),
        ("import { Lost } from './sub/unit.nx'; ", "unresolved"),
        (imp + "import { Unit } from './unit.nx'; ", "duplicate"),
        ("import { App } from './main.nx'; ", "import cycle:"),
        ("import { Unit } from '@naxus/../unit'; ", "NX2612 invalid import or undeclared dependency"),
    ]
    (root / "unit.nx").write_text("class Unit {}")
    for imports, reason in cases:
        main.write_text(imports + app)
        run(STAGE0, "check", main, status=1)
        output = run(binary, "sources", main, ROOT / "packages", status=1)
        message = output[3] if output[0] == str(main) else output[0]
        assert message.startswith(reason), (reason, output)


def project(sdk):
    check_channels(sdk)
    check_cancellation(sdk)
    check_capture(sdk)
    cli = sdk / "bin/naxus"
    driver = sdk / "bin/naxus-compiler"
    run(driver, "check", ROOT / ENTRIES[0], ROOT / "packages")
    for profile in ("debug", "release"):
        flags = ["--release"] if profile == "release" else []
        run(cli, "test", "--all", *flags, timeout=600)
        run(cli, "build", *flags, timeout=600)
        binary = ROOT.parent / ".naxus/out/compiler" / profile / "compiler"
        run(binary, status=2)
        for name in ENTRIES:
            run(binary, "check", ROOT / name, ROOT / "packages")
            files, edges = compare(binary, ROOT / name, driver)
            print(f"{profile} {name}: {files} files, {edges} import bindings", flush=True)
        # The standalone IR and allocation suites consume this conventional path.
        dest = ROOT / "out" / profile
        dest.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest) as tmp:
            copy = Path(tmp) / "compiler"
            shutil.copy2(binary, copy)
            copy.replace(dest / "compiler")


def legacy():
    with TemporaryDirectory(prefix="nx 日本 ") as tmp:
        old = Path(tmp).resolve() / "alpha2"
        snapshot(ALPHA, old, "compiler/src", "compiler/naxus.toml", "compiler/examples/compiler-mini/self")
        # Both loaders must resolve SDK files to the same physical paths.
        (old / "compiler/packages").symlink_to(ROOT / "packages")
        for profile in ("debug", "release"):
            binary = ROOT / "out" / profile / "compiler"
            for name in ENTRIES:
                entry = old / "compiler" / name
                run(STAGE0, "check", entry)
                compare(binary, entry)
            folder = old / profile
            folder.mkdir()
            fixtures(binary, folder)
            print(f"{profile}: Rust reference loader cases passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current-only", action="store_true")
    args = parser.parse_args()
    project(workspace_sdk())
    if not args.current_only:
        legacy()
