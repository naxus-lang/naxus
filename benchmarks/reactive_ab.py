"""Isolate accumulator representation using the same compiler and workload."""
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from adapter import HERE, script
from reactive import render, workload

repo = HERE.parent
cc = script(repo, "split_build").clang_path()
rounds = 1000
spec = workload("fanout", 64)
with TemporaryDirectory() as tmp:
    folder = Path(tmp)
    host, nx, ir = (folder / n for n in ("host.c","main.nx","main.ll"))
    host.write_text(render("host.c", spec, rounds, 100))
    source = render("main.nx", spec, rounds, 100)
    old = source.replace("total: int","total: double").replace(
        "(this.total*33+x)%1000003","double((int(this.total)*33+x)%1000003)").replace(
        "this.total=0;", "this.total=0.0;").replace("return double(this.total);","return this.total;")
    samples = {}
    for name, code in [("double", old), ("int", source)]:
        nx.write_text(code)
        run([repo/"target/debug/naxus", "compile", nx, "-o", ir], check=True)
        ir.write_text(ir.read_text().replace("define i32 @main()", "define internal i32 @unused_main()"))
        opts = [cc, "-O2", "-Wno-override-module", ir]
        asm = run([*opts,"-S","-o","-"],check=True,text=True,capture_output=True).stdout
        print(name, {op:asm.count(op) for op in ("fcvtzs","scvtf","smulh")})
        run([*opts,host,"-o",folder/name],check=True)
        samples[name] = []
    for i in range(16):
        for name in list(samples)[::1 if i%2 else -1]:
            proc = run([folder/name],capture_output=True,text=True,check=True)
            total, ns = map(int,proc.stdout.split())
            assert total == spec["answer"] * rounds
            samples[name].append(ns/1e6)
    print({name:median(times) for name,times in samples.items()})
