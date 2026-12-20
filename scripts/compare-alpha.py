"""Compare both compilers on the *same* example tree, without touching its output."""
import argparse
import difflib
from pathlib import Path
import subprocess
import tempfile


def compile_example(compiler, source, output):
    # Both commands receive the same output path, including in diagnostics.
    output.unlink(missing_ok=True)
    result = subprocess.run(
        [compiler, "compile", source, "-o", output],
        capture_output=True, timeout=60,
    )
    ir = output.read_bytes() if output.is_file() else b""
    return result.returncode, result.stdout, result.stderr, ir


def compare(baseline, compiler, examples):
    invalid = examples / "di-scopes/invalid/main.nx"
    sources = sorted(examples.rglob("main.nx"))
    if invalid not in sources or len(sources) < 2:
        raise SystemExit(f"incomplete example tree: {examples}")
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "module.ll"
        for source in sources:
            before = compile_example(baseline, source, output)
            after = compile_example(compiler, source, output)
            if source == invalid:
                if before[0] != 1 or before[3] or b"AuditService" not in before[2]:
                    raise SystemExit(f"{source}: unexpected baseline diagnostic {before[:3]}")
            elif before[0] != 0 or not before[3]:
                raise SystemExit(f"{source}: baseline failed {before[:3]}")
            if before[:3] != after[:3]:
                raise SystemExit(f"{source}: status or output differs\n{before[:3]}\n{after[:3]}")
            if before[3] != after[3]:
                lines = [ir.decode().splitlines() for ir in (before[3], after[3])]
                diff = difflib.unified_diff(*lines, "alpha", "candidate", lineterm="")
                raise SystemExit(f"{source}: IR differs\n" + "\n".join(diff)[:1600])
    print(f"{len(sources) - 1} identical IR files, 1 rejected example, all diagnostics and statuses match")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="path to the Alpha SDK bin/naxus")
    parser.add_argument("--compiler", type=Path, default=Path("target/release/naxus"))
    parser.add_argument("--examples", type=Path, default=Path("examples"))
    args = parser.parse_args()
    compare(args.baseline.resolve(), args.compiler.resolve(), args.examples.resolve())
