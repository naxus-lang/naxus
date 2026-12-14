"""A reachable DI tree, with the same leaf edited for both build modes."""
import argparse
from di_tree import generate
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

parser = argparse.ArgumentParser()
parser.add_argument("--compiler", type=Path, default=Path("target/release/naxus"))
parser.add_argument("--sizes", nargs="+", type=int, default=[100, 500, 1000, 5000])
parser.add_argument("--runs", type=int, default=11)
parser.add_argument("--steps", type=int, default=8)
args = parser.parse_args()
compiler = args.compiler.resolve()


def measure(root, mode):
    command = [compiler, "compile", "main.nx", "--timings", "-o", "out.ll"]
    if mode != "full":
        command.append("--incremental")
    p = run(command, cwd=root, text=True, capture_output=True)
    assert p.returncode == 0, p.stderr
    if mode == "hit":
        assert "cache hit" in p.stderr, p.stderr
    if mode == "edit":
        assert f"reused={size-1} parsed=1 " in p.stderr, p.stderr
    return {f[1]: int(f[2]) for line in p.stderr.splitlines()
            if (f := line.split()) and f[0] == "timing"}


print("files mode lookup load resolve check emit write cache_store total (us)", flush=True)
for size in args.sizes:
    assert size > 1 and args.runs > 0
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        leaf = generate(root, size, args.steps)
        original = leaf.read_text()
        output = root / "out.ll"
        samples = {k: [] for k in ("full", "edit", "hit")}
        measure(root, "cold")
        previous = output.read_bytes()
        for i in range(args.runs + 1):
            leaf.write_text(original.replace(f"= {size-1}.0;", f"= {size+i}.0;"))
            order = ("full", "edit") if i % 2 else ("edit", "full")
            for mode in (*order, "hit"):
                phases = measure(root, mode)
                if i:
                    samples[mode].append(phases)
                if mode == order[0]:
                    current = output.read_bytes()
                    assert current != previous
                    previous = current
                else:
                    assert output.read_bytes() == current, (size, i, mode)
        for mode, rows in samples.items():
            names = "lookup load resolve check emit write cache_store total".split()
            print(size, mode, *(median(r[k] for r in rows) if k in rows[0] else "-" for k in names),
                  flush=True)
