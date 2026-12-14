"""Compare time from naxus invocation to completed native link, in milliseconds."""
import argparse
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

from di_tree import generate
from split_build import Builder, ROOT, command

parser = argparse.ArgumentParser()
parser.add_argument("--sizes", nargs="+", type=int, default=[100, 500, 1000, 5000])
parser.add_argument("--runs", type=int, default=5)
parser.add_argument("--edit-root", action="store_true", help="edit App instead of the last leaf")
parser.add_argument("--units", type=int, default=4)
parser.add_argument("--steps", type=int, default=8)
parser.add_argument("--opt", nargs="+", choices=["0", "2"], default=["0", "2"])
parser.add_argument("--thinlto", action="store_true", help="compare direct ThinLTO instead of llvm-split")
args = parser.parse_args()
assert args.units > 1 and args.runs > 0


def execute(path):
    p = run([path], capture_output=True, timeout=30)
    assert p.returncode >= 0, p
    return p.returncode, p.stdout, p.stderr


with TemporaryDirectory() as tmp:
    base = Path(tmp)
    builder = Builder(ROOT / "target/release/naxus", base / "cache")
    if args.thinlto:
        print("thin: reused counts pre-link bitcode only, link includes native code generation")
    print("opt files mode reused front split objects link total (ms)", flush=True)
    for opt in args.opt:
        flags = "-O" + opt
        rt = base / "runtime.o"
        command(builder.clang, flags, "-c", ROOT / "runtime/naxus_rt.c", "-o", rt)
        for size in args.sizes:
            assert size > 1
            root = base / f"{opt}-{size}"
            root.mkdir()
            leaf = generate(root, size, args.steps)
            source = root / "main.nx"
            exe = root / "program"
            edited = source if args.edit_root else leaf
            initial = 0 if args.edit_root else size - 1
            original = edited.read_text()
            variant = "thin" if args.thinlto else "edit"
            modes = ("full", variant, "direct")
            hit_modes = ("thin-hit" if args.thinlto else "hit", "direct-hit")
            cold = "thin-cold" if args.thinlto else "cold"
            rows = {mode: [] for mode in (cold, "direct-cold", *modes, *hit_modes)}
            for mode in (variant, "direct"):
                stats = builder.build(source, exe, [rt], args.units, flags,
                                      direct=mode != "edit", thinlto=mode == "thin")
                assert stats["reused"] == 0
                rows[cold if mode == variant else "direct-cold"].append(stats)
                if mode == variant:
                    previous = execute(exe)
                else:
                    assert execute(exe) == previous
            for i in range(args.runs + 1):
                edited.write_text(original.replace(f"let value = {initial}.0;", f"let value = {initial+i+1}.0;"))
                order = modes[i % 3:] + modes[:i % 3]
                for mode in (*order, *hit_modes):
                    count = 1 if mode == "full" else args.units
                    stats = builder.build(source, exe, [rt], count, flags,
                                          direct=mode.startswith(("direct", "thin")),
                                          thinlto=mode.startswith("thin"))
                    result = execute(exe)
                    if mode == order[0]:
                        assert result[0] == (previous[0] + 1) % 256, (previous, result)
                        previous = result
                    assert result == previous, (mode, size, result, previous)
                    if mode.endswith("hit"):
                        assert stats["reused"] == count, stats
                    if mode in (variant, "direct"):
                        assert 0 < stats["reused"] < count, stats
                    if i:
                        rows[mode].append(stats)
            for mode, samples in rows.items():
                print(flags, size, mode, median(r["reused"] for r in samples),
                      *(f"{median(r[k] for r in samples)/1e6:.2f}"
                        for k in ("front", "split", "objects", "link", "total")), flush=True)
