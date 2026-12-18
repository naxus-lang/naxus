"""Measure dynamic provider subscriptions separately from lexical fan-out."""
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
from statistics import median
from tempfile import TemporaryDirectory

from adapter import HERE, digest, run, script, native_links
from measure import require

repo = HERE.parent
cc = script(repo, "split_build").clang_path()
src = [HERE/"reactive_runtime.c", repo/"runtime/naxus_reactive.c"]
data = dict(platform=platform.platform(), compiler=run([cc,"--version"]).stdout.splitlines()[0],
            sources={p.name:digest(p) for p in src}, rounds=100000, samples_ns={})
with TemporaryDirectory() as tmp:
    exe = Path(tmp)/"bench"
    run([cc, "-O2", *src, "-o", exe])
    for i in range(17):
        sample = run([exe])
        if i >= 2:
            for line in sample.stdout.splitlines():
                key, ns = line.split()
                data["samples_ns"].setdefault(key, []).append(float(ns))
    run([cc, "-O2", "-include", repo/"scripts/track-alloc.h", "-DNX_ALLOC_PROFILE", *src,
         repo/"scripts/track-alloc.c", "-o", exe])
    result = run([exe])
    require("remaining=0 live=0" in result.stderr, result.stderr)
    data["profile"] = result.stderr.strip()
    # Include lowering, unlike the isolated C measurements above.
    folder = Path(tmp)
    nx, ir, host = (folder/n for n in ("main.nx", "main.ll", "host.c"))
    from reactive import render
    for key, setup, publish, expected in (
        ("chain256", "s.filter(x=>x%2==0).map(x=>x+1).take(64).subscribe(x=>this.record(x));",
         "s.next(i);", 4096),
        ("slow256", "s.subscribeAsync(x=>this.save(x),{capacity:8,overflow:Overflow.DropOldest});",
         "s.next(i);", sum(range(248,256))),
    ):
        nx.write_text("""class App {
          private total: double;
          record(x:int):void {this.total=this.total+double(x);}
          async save(x:int):Future<int>{await Task.yield();this.record(x);return x;}
          async run(){
            this.total=0.0;
            let s=new Subject<int>();
            SETUP
            for(let i=0;i<256;i=i+1){PUBLISH}
            s.complete();
            return this.total;
          }
        }""".replace("SETUP",setup).replace("PUBLISH",publish))
        host.write_text(render("host.c", {"answer":expected}, 10000, 100))
        run([repo/"target/debug/naxus","compile",nx,"-o",ir])
        ir.write_text(ir.read_text().replace("define i32 @main()", "define internal i32 @unused_main()"))
        run([cc, "-O2", "-Wno-override-module", ir, host, *native_links(repo,ir), "-o",exe])
        data["sources"][key] = digest(nx)
        data["samples_ns"][key] = [int(run([exe]).stdout.split()[1])/10000 for _ in range(15)]
    data["batch_rounds"] = 10000
data["median_ns"] = {k:median(v) for k,v in data["samples_ns"].items()}
dest = repo/"out/perf/reactive"/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
dest.mkdir(parents=True)
(dest/"report.json").write_text(json.dumps(data,indent=2)+"\n")
print(data["median_ns"], data["profile"], dest)
