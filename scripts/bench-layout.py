"""Measure generated records separately from compiler timings. Optional --before <compiler>."""
from pathlib import Path
from statistics import median
from subprocess import run, check_output
from tempfile import TemporaryDirectory
import argparse

from di_tree import generate
from split_build import clang_path

parser = argparse.ArgumentParser()
parser.add_argument("--before", type=Path)
args = parser.parse_args()
current = Path("target/release/naxus").resolve()
compilers = [current] if not args.before else [args.before.resolve(), current]


def compile_times(main, ir):
    samples = {c: [] for c in compilers}
    for i in range(12):
        for compiler in (compilers if i % 2 else compilers[::-1]):
            p = run([compiler, "compile", main, "-o", ir, "--timings"],
                    capture_output=True, text=True, check=True)
            timings = {line.split()[1]: int(line.split()[2]) for line in p.stderr.splitlines()
                       if line.startswith("timing ")}
            if i:
                samples[compiler].append(timings)
    for compiler, data in samples.items():
        print(main.parent.name, compiler.name, "check/emit/total us",
              *[median(s[k] for s in data) for k in ("check", "emit", "total")])


with TemporaryDirectory() as tmp:
    root = Path(tmp)
    ir = root/"app.ll"
    for case in ("compiler-mini/self/src", "cqrs-strict"):
        compile_times(Path("examples")/case/"main.nx", ir)
    tree = root/"di5000"
    tree.mkdir()
    generate(tree, 5000, 0)
    compile_times(tree/"main.nx", ir)

    (root/"clock-ffi.nx").write_text(
        "extern function nx_bench_start(): void;\nextern function nx_bench_int(n: int): void;\n")
    main = root/"main.nx"
    main.write_text("""import { Particle } from './particle.nx';
import { nx_bench_start, nx_bench_int } from './clock-ffi.nx';
class App {
  process(): int {
    let rows = new List<Particle> {};
    for (let i = 0; i < 1000000; i = i + 1) {
      rows.add(new Particle { id: i, x: i32(i), active: true, group: u8(1) });
    }
    nx_bench_int(rows.length());
    nx_bench_start();
    let sum = 0;
    for (let i = 0; i < 1000000; i = i + 1) {
      let row = rows[i];
      if (row.active) { sum = sum + row.id + int(row.x); }
    }
    nx_bench_int(sum);
    nx_bench_start();
    return sum;
  }
  run() {
    nx_bench_start();
    let result = this.process();
    nx_bench_int(result);
    return 0.0;
  }
}
""")
    programs = {}
    for mode, fields in [
        ("wide", "active: boolean; id: int; x: i32; group: u8;"),
        ("compact", "id: int; x: i32; active: boolean; group: u8;"),
    ]:
        (root/"particle.nx").write_text("struct Particle { "+fields+" }")
        print(check_output([current, "layout", main], text=True).splitlines()[0])
        run([current, "compile", main, "-o", ir], check=True)
        programs[mode] = root/mode
        run([clang_path(), "-O2", "-Wno-override-module", ir, "scripts/runtime-clock.c",
             *[f"runtime/naxus_{s}.c" for s in ("rt", "list", "map", "json")],
             "-o", programs[mode]], check=True)
    results = {k: [] for k in programs}
    for i in range(12):
        for mode in (list(programs) if i % 2 else list(programs)[::-1]):
            values = list(map(int, check_output([programs[mode]]).split()))
            assert values[1::2] == [1000000, 999999000000, 999999000000], values
            if i:
                results[mode].append(values[::2])
    for mode, data in results.items():
        print(mode, "add/scan/return+drop ms", *[round(median(v)/1e6, 5) for v in zip(*data)])
