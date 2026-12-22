"""Run hostile and generated source files in bounded, isolated CLI processes."""
import argparse
from pathlib import Path
import random
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
MODES = (
    ("check", "main.nx"),
    ("compile", "main.nx", "-o", "serial.ll"),
    ("compile", "main.nx", "--parse-jobs", "2", "-o", "parallel.ll"),
    ("compile", "main.nx", "--incremental", "-o", "cached.ll"),
)


def app(body):
    return "class App { run() { " + body + " return 0.0; } }"


def cases(seed):
    for text in ["class App {", "class App { run(x: List<", "class App { run(){ let x = '猫",
                 "class App { run(){ return this.", "import { App } from "]:
        yield "incomplete", text, "!>"
    n = 8192
    for label, expr in [
        ("parentheses", "(" * n + "1" + ")" * n),
        ("type", "new " + "List<" * n + "int" + ">" * n + " {}"),
        ("postfix", "this" + ".f()" * n),
        ("index", "a" + "[0]" * n),
        ("binary", "1+" * n + "1"),
        ("unary", "-" * n + "1"),
        ("assignment", "a=" * n + "1"),
        ("combined", "(" * 8 + "1" + ("+1" * 32 + ")") * 8),
    ]:
        yield label, app("let a = " + expr + ";"), "構文の入れ子が深すぎます"
    yield "block", app("if (true) {" * n + "}" * n), "構文の入れ子が深すぎます"
    yield "wide block", app("let n = 0;" + "n = n + 1;" * 512), None
    yield "bounded nesting", app("let n = " + "(" * 128 + "1" + ")" * 128 + ";"), None
    rng = random.Random(seed)

    def expression(depth):
        if not depth or rng.randrange(4) == 0:
            return str(rng.randrange(10))
        op = rng.choice(["+", "-", "*", "|", "^", "&"])
        return f"({expression(depth - 1)} {op} {expression(depth - 1)})"

    for i in range(32):
        expr = expression(5)
        yield f"generated {i}", app(f"let n: int = {expr};"), None
        yield f"truncated {i}", app(f"let n: int = ({expr} + ;"), "!>"


def run(compiler, directory, label, source, expected):
    (directory / "main.nx").write_text(source)
    first = None
    for args in MODES:
        cmd = [compiler, *args]
        try:
            proc = subprocess.run(cmd, cwd=directory, capture_output=True, timeout=10)
        except subprocess.TimeoutExpired:
            raise SystemExit(f"{label} timed out: {args}")
        if proc.returncode != (1 if expected else 0) or (expected and expected.encode() not in proc.stderr):
            raise SystemExit(f"{label}: {args} exited {proc.returncode}: {proc.stderr[:500]!r}")
        if expected:
            result = proc.stdout, proc.stderr
        elif args[0] == "compile":
            result = (directory / args[-1]).read_bytes()
        else:
            continue
        if first is not None and first != result:
            raise SystemExit(f"{label}: inconsistent diagnostics or IR for {args}")
        first = result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--compiler", type=Path, default=ROOT / "target/debug/naxus")
    parser.add_argument("--seed", type=int, default=2567)
    options = parser.parse_args()
    compiler = options.compiler.resolve()
    with tempfile.TemporaryDirectory(prefix="naxus-frontend-") as tmp:
        directory = Path(tmp)
        count = 0
        for label, source, expected in cases(options.seed):
            run(compiler, directory, label, source, expected)
            count += 1
        entry = "import { A } from './a.nx'; class App { constructor(private a: A){} run(){return 0.0;} }"
        for source, expected in [
            ("import { App } from './main.nx'; class A {}", "import に循環"),
            ("class A { constructor(private me: A){} }", "DI グラフに循環"),
            ("struct A { value: A; }", "フィールドに循環"),
        ]:
            (directory / "a.nx").write_text(source)
            run(compiler, directory, expected, entry, expected)
            count += 1
        print(f"frontend: {count} cases x {len(MODES)} modes, seed {options.seed}")


if __name__ == "__main__":
    main()
