"""Compare identical workloads with independent values and lexical loans."""
from pathlib import Path
from statistics import median
from subprocess import run, check_output
from tempfile import TemporaryDirectory
import sys
from split_build import clang_path

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    main, ir = root/"main.nx", root/"test.ll"
    (root/"clock-ffi.nx").write_text("extern function nx_bench_start(): void;\nextern function nx_bench_int(n: int): void;\n")
    clock = root/"clock.c"
    clock.write_text('#include <sys/resource.h>\n' + Path("scripts/runtime-clock.c").read_text().replace(
        "int64_t elapsed = now_ns() - start;", """int64_t elapsed = now_ns() - start;
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage)) abort();
    printf("%ld ", usage.ru_maxrss);"""))
    for workload, n, fields, init, copy, borrow in [
        ("ecs", 1000000, "x:int; y:int;", "x:i, y:i",
         "let p=rows[i]; rows[i]=new Particle{x:p.x+1,y:p.y};",
         "let p=&mut rows[i]; p.x=p.x+1;"),
        ("wide", 100000, "x:int; data:Array<int,31>;", "x:i,data:new Array<int,31>{}",
         "let p=rows[i]; sum=sum+this.read(p);",
         "let p=&rows[i]; sum=sum+this.read(p);"),
        ("string", 100000, "x:int; title:string;", 'x:i,title:"example"',
         "let p=rows[i]; sum=sum+this.read(p);",
         "let p=&rows[i]; sum=sum+this.read(p);")
    ]:
        (root/"particle.nx").write_text("struct Particle {"+fields+"}")
        programs, times, rss = {}, {}, {}
        for mode, body in [("value",copy),("loan",borrow)]:
            typ = "Particle" if mode=="value" else "Ref<Particle>"
            verify = "for(let i=0;i<"+str(n)+";i=i+1){sum=sum+rows[i].x;}" if workload=="ecs" else ""
            main.write_text(f"""import {{ Particle }} from './particle.nx';
import {{ nx_bench_start, nx_bench_int }} from './clock-ffi.nx';
class App {{
  read(p:{typ}):int {{return p.x;}}
  run(){{
    let rows=new List<Particle>{{}};
    for(let i=0;i<{n};i=i+1){{rows.add(new Particle{{{init}}});}}
    let sum=0;
    nx_bench_start();
    for(let i=0;i<{n};i=i+1){{{body}}}
    {verify}
    nx_bench_int(sum);
    return 0.0;
  }}
}}""")
            programs[mode]=root/mode
            times[mode],rss[mode]=[],[]
            run(["target/release/naxus","compile",main,"-o",ir],check=True)
            run([clang_path(),"-O2","-Wno-override-module",ir,clock,
                 *[f"runtime/naxus_{s}.c" for s in ("rt","map","list","json")],
                 "-o",programs[mode]],check=True)
        for i in range(12):
            for mode in list(programs)[::1 if i%2 else -1]:
                peak, ns, checksum=map(int,check_output([programs[mode]]).split())
                assert checksum==n*(n-1)//2+(n if workload=="ecs" else 0)
                if i:
                    times[mode].append(ns/1e6)
                    rss[mode].append(peak if sys.platform=="darwin" else peak*1024)
        for mode in programs:
            print(workload,n,mode,round(median(times[mode]),4),"ms",median(rss[mode]),"peak RSS bytes")
