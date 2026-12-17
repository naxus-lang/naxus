"""Fixed-work M21 comparisons. Time the entire executable, including startup."""
import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from split_build import clang_path, runtime_links


def source(mode, workers):
    if mode == "spawn":
        body = "Thread.scope(s => {" + "s.spawn(() => 1);" * workers + "});"
    else:
        step = {"compute": "for (let k=0; k<256; k=k+1) { v=(v*33+17)%1000003; }",
                "shared": "total.fetchAdd(1, MemoryOrder.Relaxed);",
                "local": "v=v+1;"}[mode]
        result = "total.load()" if mode == "shared" else "pool.sum(values, v => v)"
        total = "let total=new Atomic<int>(0);" if mode == "shared" else ""
        body = f"""
        let values = new List<int> {{}};
        for (let i=0; i<65536; i=i+1) {{ values.add(i); }}
        let pool = new ThreadPool({workers});
        {total}
        for (let r=0; r<4; r=r+1) {{
          pool.forEach(values, v => {{ {step} }});
        }}
        console.log({result});"""
    return "class App { run() {" + body + " return 0.0; } }"


def execute(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)


def measure(d, mode, runs):
    samples = {n: [] for n in (1, 2, 4, 8)}
    result = []
    expected = None
    for n in samples:
        app, ir, exe = d/"main.nx", d/"app.ll", d/str(n)
        app.write_text(source(mode, n))
        execute([ROOT/"target/debug/naxus", "compile", app, "-o", ir])
        execute([clang_path(), "-O2", ir, *runtime_links([ir]), "-o", exe])
        warmup = execute([d/"rss", exe])
        if expected is None:
            expected = warmup.stdout
        assert warmup.stdout == expected
        result.append(dict(mode=mode, workers=n, rss_bytes=int(warmup.stderr.split("=")[1]),
                           exe_bytes=exe.stat().st_size, times_ms=samples[n]))
    for i in range(runs):
        order = list(samples)
        j = i % len(order)
        for n in order[j:] + order[:j]:
            start = time.perf_counter_ns()
            output = execute([d/str(n)])
            samples[n].append((time.perf_counter_ns()-start)/1e6)
            assert output.stdout == expected
    for row in result:
        row["median_ms"] = statistics.median(row["times_ms"])
        print(mode, row["workers"], "%.3f ms" % row["median_ms"], row["rss_bytes"], "B RSS")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", default=11, type=int)
    parser.add_argument("--out", type=Path, default=ROOT/"out/perf/threads.json")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("runs must be positive")
    with tempfile.TemporaryDirectory() as folder:
        d = Path(folder)
        execute([clang_path(), ROOT/"benchmarks/rss.c", "-o", d/"rss"])
        rows = []
        for mode in ["compute", "local", "shared", "spawn"]:
            rows.extend(measure(d, mode, args.runs))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(rows, indent=2) + "\n")
