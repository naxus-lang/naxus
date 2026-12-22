"""Compare the Naxus loader to Stage 0. No precomputed source list."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
STAGE0 = ROOT / "target/debug/naxus"
ORACLE = ROOT / "target/debug/examples/syntax-dump"
PROJECT = ROOT / "naxus-compiler"
ENTRY = PROJECT / "src/main.nx"


def run(*args, cwd=ROOT, status=0):
    p = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=60)
    assert p.returncode == status, (args, p.returncode, p.stdout, p.stderr)
    return p.stdout.splitlines()


def compare(binary, entry):
    expected = run(ORACLE, "--sources", entry)
    actual = run(binary, "sources", entry, ROOT / "packages")
    assert sorted(actual) == sorted(expected) and len(set(actual)) == len(actual)
    lines = run(binary, "imports", entry, ROOT / "packages")
    assert len(lines) % 9 == 0
    expected_edges = run(ORACLE, "--imports", entry)
    assert len(expected_edges) % 4 == 0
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
    assert sorted(bindings) == sorted(expected_edges[i:i+4] for i in range(0, len(expected_edges), 4))
    assert targets == set(actual) - {str(entry.resolve())}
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
        ("import { App } from './main.nx'; ", "cycle"),
        ("import { Unit } from '@naxus/../unit'; ", "invalid"),
    ]
    (root / "unit.nx").write_text("class Unit {}")
    for imports, reason in cases:
        main.write_text(imports + app)
        run(STAGE0, "check", main, status=1)
        output = run(binary, "sources", main, ROOT / "packages", status=1)
        assert output[0].startswith(reason), (reason, output)


if __name__ == "__main__":
    run(STAGE0, "check", ENTRY)
    for profile in ("debug", "release"):
        flags = ["--release"] if profile == "release" else []
        run(STAGE0, "test", "--all", *flags, cwd=PROJECT)
        run(STAGE0, "build", *flags, cwd=PROJECT)
        binary = PROJECT / "out" / profile / "naxus"
        run(binary, status=2)
        files, edges = compare(binary, ENTRY)
        compare(binary, ROOT / "examples/compiler-mini/self/src/main.nx")
        with TemporaryDirectory(prefix="nx 日本 ") as tmp:
            fixtures(binary, Path(tmp).resolve())
        print(f"{profile}: {files} compiler files, {edges} import bindings, loader cases passed")
