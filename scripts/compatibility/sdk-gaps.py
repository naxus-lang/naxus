"""Supplement the common suite with migration checks that may still differ."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]


def run(cli, root, *args):
    env = {**os.environ, "NAXUS_SDK": str(cli.parents[1])}
    p = subprocess.run([cli, *args], cwd=root, env=env, capture_output=True, text=True, timeout=60)
    if p.returncode < 0:
        raise RuntimeError((cli, args, p.returncode))
    return dict(status=p.returncode, stdout=p.stdout.replace(str(root), "<root>"),
                stderr=p.stderr.replace(str(root), "<root>"))


def mock(root, case):
    src = root / "src"
    prefix = "import { Item } from './item.nx';\n" if case in ("record", "throw") else ""
    extra = {"arity": "find(id: int, n: int): int { return 4; }",
             "ambiguous": "find(id: string): int { return 4; }"}.get(case, "")
    sig = "Item { return new Item { value: 5 }; }" if case == "record" else "int { return 5; }"
    (src / "store.nx").write_text(prefix + "class Store { find(id: int): " + sig + extra + " }")
    action = {"record": "thenReturn(new Item { value: 12 })",
              "throw": "thenThrow(new Item { value: 12 })",
              "expression": "thenReturn(10 + 2)"}.get(case, "thenReturn(12)")
    body = {"record": "let x = this.store.find(1); Expect.equal(x.value, 12);",
            "missing": "Expect.equal(this.store.find(2), 12);"}.get(case, "Expect.equal(this.store.find(1), 12);")
    (src / "store.test.nx").write_text(prefix + f"""import {{ Test, Mock, Expect }} from '@naxus/test';
import {{ Store }} from './store.nx';
class StoreTest {{
  constructor(@Mock() private store: Store) {{}}
  @Test() one() {{
    Mock.when(this.store.find(1)).{action};
    {body}
  }}
}}
""")


def survey(cli, root):
    src = root / "src"
    src.mkdir(parents=True)
    config = root / "naxus.toml"
    base = 'name="sample"\nversion="0.1.0"\nentry="src/main.nx"\n'
    config.write_text(base)
    (src / "main.nx").write_text('class App { run() { return "ready"; } }')
    (src / "item.nx").write_text("struct Item { value: int; }")
    cases = {}
    for name in ("scalar", "record", "throw", "arity", "ambiguous", "expression", "missing"):
        mock(root, name)
        cases[name] = run(cli, root, "test", "--json")
    for name, example, flags in [
        ("clock", "async-clock", ["--entry", "baremetal", "--async-driver", "clock"]),
        ("stack", "di-scopes", ["--di-stack"]),
        ("injection", "compose", ["--di-stack"]),
    ]:
        entry = (ROOT / "examples" / example / "main.nx").resolve(strict=True)
        dest = root / (name + ".ll")
        cases[name] = run(cli, root, "compile", entry, *flags, "-o", dest)
        assert dest.is_file() == (cases[name]["status"] == 0)
    for level in (0, 1, 2, 3, 4):
        config.write_text(base + f"[build.release]\noptimization={level}\n")
        cases[f"level{level}"] = run(cli, root, "build", "--release")
    return cases


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("rust", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        old = survey(args.rust.resolve() / "bin/naxus", root / "reference")
        new = survey(args.candidate.resolve() / "bin/naxus", root / "candidate")
    gaps = []
    for name, ref in old.items():
        result = new[name]
        if ref["status"] != result["status"] or (ref["status"] and ref != result):
            gaps.append(name)
        print(name, ref["status"], result["status"], "review" if name in gaps else "same status")
    with args.report.open("x") as out:
        json.dump(dict(reference=old, candidate=new, review=gaps), out, ensure_ascii=False, indent=2)
    if args.strict and gaps:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
