"""Measure work inside App.run, excluding launch, DI setup, output and linking."""
import argparse
from pathlib import Path
from shutil import copytree
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

from di_tree import generate
from split_build import Builder, ROOT, command

parser = argparse.ArgumentParser()
parser.add_argument("--runs", type=int, default=12)
parser.add_argument("--sizes", type=int, nargs="*", default=[100, 1000, 5000])
parser.add_argument("--opt", choices=["0", "2"], nargs="+", default=["0", "2"])
parser.add_argument("--thinlto", action="store_true", help="compare direct ThinLTO instead of llvm-split")
parser.add_argument("--graphs",action="store_true")
parser.add_argument("--jobs",type=int,default=1)
parser.add_argument("--units",type=int,default=4)
args = parser.parse_args()
if args.runs < 1 or any(n < 2 for n in args.sizes):
    parser.error("positive sample count and DI sizes >= 2 required")


def instrument(main, prefix, body, count, expected, floating=False):
    kind = "double" if floating else "int"
    suffix = ".0" if floating else ""
    (main.parent / "clock-ffi.nx").write_text(
        f"extern function nx_bench_start(): void;\nextern function nx_bench_{kind}(v: {kind}): void;\n")
    main.write_text(f"""import {{ nx_bench_start, nx_bench_{kind} }} from './clock-ffi.nx';
{prefix}
  run() {{
    let total = 0{suffix};
    nx_bench_start();
    for (let i = 0{suffix}; i < {count}{suffix}; i = i + 1{suffix}) {{
      {body}
    }}
    nx_bench_{kind}(total);
    return 0.0;
  }}
}}
""")
    return main, count, expected


def workloads(root):
    copytree(ROOT / "stdlib", root / "stdlib")
    copytree(ROOT / "packages", root / "packages")
    for name in ("compiler-mini", "cqrs", "bench"):
        copytree(ROOT / "examples" / name, root / name)
    main = root / "compiler-mini/main.nx"
    prefix = main.read_text().split("  run()")[0]
    count = 40000
    yield "compiler-mini", instrument(main, prefix, """
      let tokens = this.lexer.tokenize("let article7 = 123 + 456;");
      let tree = this.parser.parse(tokens);
      total = total + tree.name.length() + tree.left.length() + tree.operator.length() + tree.right.length();
    """, count, count * 15)

    main = root / "cqrs/main.nx"
    count = 2000000
    yield "query-bus", instrument(main, main.read_text().split("  run()")[0], """
      let request = new GetUser { id: i & 1 };
      let name = this.queries.execute(request);
      total = total + name.length();
    """, count, count * 6)

    main = root / "bench/main.nx"
    service = main.with_name("bench-service.nx")
    service.write_text(service.read_text().replace("run()", "run(seed: double)")
                       .replace("let s = 0.0;", "let s = seed;"))
    count = 4000
    yield "bench", instrument(main, main.read_text().split("  run()")[0],
                              "total = total + this.bench.run(i);", count,
                              50005000 * count + count * (count - 1) // 2, True)

    for size in args.sizes:
        folder = root / f"di-{size}"
        folder.mkdir()
        generate(folder, size, 8)
        # Every node consumes a varying seed so a fixed tree cannot be folded away.
        for path in folder.glob("*.nx"):
            text = path.read_text().replace("run(): double", "run(seed: double): double")
            text = text.replace(".run();", ".run(seed);").replace("let value = ", "let value = seed + ")
            path.write_text(text)
        main = folder / "main.nx"
        prefix = main.read_text().rstrip().removesuffix("}").replace("  run(", "  step(")
        count = max(1, 10000000 // size)
        expected = count * (size * (size - 1) // 2 + size * 36) + size * count * (count - 1) // 2
        yield folder.name, instrument(main, prefix, "total = total + this.step(i);",
                                      count, expected, True)


def sample(exe, expected):
    p = run([exe], text=True, capture_output=True, timeout=60)
    assert p.returncode == 0 and not p.stderr, p
    elapsed, value = p.stdout.split()
    assert float(value) == expected and int(elapsed) > 0, (exe, value, expected)
    return int(elapsed) / 1e6


with TemporaryDirectory() as tmp:
    root = Path(tmp)
    builder = Builder(ROOT / "target/release/naxus", root / "cache")
    links = []
    for source in [ROOT / "scripts/runtime-clock.c", *[
            ROOT / "runtime" / f"naxus_{name}.c" for name in ("rt", "list", "map", "json")]]:
        obj = root / (source.stem + ".o")
        command(builder.clang, "-O2", "-c", source, "-o", obj)
        links.append(obj)
    print("case opt iterations mode median_ms mad_ms vs_full checksum", flush=True)
    for case, (main, count, expected) in workloads(root):
        for opt in args.opt:
            modes = ["full", "thin" if args.thinlto else "external", "direct"]
            if args.graphs:
                modes = ["full","direct","di","calls","thin"]
            rows = {k: [] for k in modes}
            for mode in modes:
                builder.build(main, root / mode, links, 1 if mode == "full" else args.units,
                              "-O" + opt, direct=mode not in ("full", "external"), thinlto=mode == "thin",
                              partition=mode if mode in ("di", "calls") else "hash", jobs=args.jobs)
                sample(root / mode, expected)
            for i in range(args.runs):
                for mode in modes[i % len(modes):] + modes[:i % len(modes)]:
                    rows[mode].append(sample(root / mode, expected))
            for mode, values in rows.items():
                ms = median(values)
                mad = median(abs(x - ms) for x in values)
                print(case, "-O" + opt, count, mode, f"{ms:.3f}", f"{mad:.3f}",
                      f"{(ms / median(rows['full']) - 1) * 100:+.1f}%", expected, flush=True)
