"""Link identical Naxus IR with each runtime, then alternate the execution order."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import socket
from statistics import median
from tempfile import TemporaryDirectory

from adapter import digest, native_links, run, script
from async_languages import execute, render, runtime_scope, workload

ROOT = Path(__file__).resolve().parents[1]
CASES = {"timer": 50, "file": 100, "socket": 500, "cancel": 5000, "lines": 3, "park": 10}


def program(folder, name, compiler, fds):
    # The registration stress test exercises the scheduler ABI without sleeping.
    if name == "park":
        return [Path(__file__).with_name("async-src")/"park.c"], 1024
    if name == "lines":
        (folder/"input.txt").write_bytes(b"abcdefghijklmno\n"*2048)
        source = """class App { async run() {
          let count=0;
          for await (let line of Task.readLinesAsync("input.txt")) {
            if(line!="abcdefghijklmno"){return -1.0;}
            count=count+1;
          }
          return double(count);
        }}"""
        answer = 2048
    else:
        spec = workload(name, 8)
        spec["descriptors"] = fds
        source, answer = render("main.nx", spec, CASES[name], 2), spec["answer"]
        if name == "file":
            (folder/"input.txt").write_bytes(b"a"*4096)
    main, ir = folder/"main.nx", folder/"app.ll"
    main.write_text(source)
    run([compiler, "compile", main, "-o", ir])
    run(["llvm-as", ir, "-o", "/dev/null"])
    ir.write_text(ir.read_text().replace("define i32 @main()", "define internal i32 @unused_main()"))
    return [ir], answer


def measure(repo, cc, runtimes, folder, name, runs, fds):
    folder.mkdir()
    code, answer = program(folder, name, repo/"target/release/naxus", fds)
    host = folder/"host.c"
    host.write_text(render("host.c", dict(workload("immediate",1), expected=[answer]),
                           CASES[name], 2))
    links = native_links(repo, code[0]) if name != "park" else [
        repo/"runtime/naxus_async.c", repo/"runtime/naxus_core.c", "-pthread"]
    samples = {}
    for label, runtime in runtimes.items():
        app = folder/label
        deps = [runtime/p.name if isinstance(p, Path) and p.suffix == ".c" else p for p in links]
        run([cc, "-Wno-override-module", "-O2", *code, host, *runtime_scope(runtime, code[0]), *deps, "-o", app])
        samples[label] = dict(bytes=app.stat().st_size, runtime_ms=[])
    for i in range(runs):
        for label in (list(samples) if i % 2 == 0 else reversed(samples)):
            sample = execute(folder/label, answer*CASES[name], fds=fds)
            samples[label]["runtime_ms"].append(sample["runtime_ms"])
    print(name, *(f"{key}={median(row['runtime_ms']):.3f}ms" for key,row in samples.items()), flush=True)
    return dict(rounds=CASES[name], source_sha256=digest(code[0]), samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT)
    parser.add_argument("--baseline", type=Path, help="previous runtime directory")
    parser.add_argument("--runs", type=int, default=9)
    parser.add_argument("--cases", choices=CASES, nargs="+", default=list(CASES))
    parser.add_argument("--out", type=Path, default=ROOT/"out/perf/async-runtime")
    args = parser.parse_args()
    if args.runs < 1 or len(args.cases) != len(set(args.cases)):
        parser.error("positive runs and distinct cases required")
    repo = args.compiler.resolve()
    cc = script(repo, "split_build").clang_path()
    runtimes = {"baseline":args.baseline.resolve()} if args.baseline else {}
    runtimes["current"] = repo/"runtime"
    results = {}
    with TemporaryDirectory() as tmp:
        for name in args.cases:
            with ExitStack() as stack:
                fds = []
                if name == "socket":
                    for _ in range(8):
                        fds.extend(stack.enter_context(s).fileno() for s in socket.socketpair())
                results[name] = measure(repo, cc, runtimes, Path(tmp)/name, name, args.runs, fds)
    out = args.out/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    out.mkdir(parents=True)
    data = dict(platform=platform.platform(), compiler=digest(repo/"target/release/naxus"),
                runtime={k:digest(v/"naxus_async.c") for k,v in runtimes.items()}, cases=results)
    (out/"report.json").write_text(json.dumps(data,indent=2)+"\n")
    print(out/"report.json")


if __name__ == "__main__":
    main()
