"""Validate real suspension, lexical captures, state lifetimes and the no-OS entry."""
import os
import re
from pathlib import Path
from subprocess import run, TimeoutExpired
from tempfile import TemporaryDirectory

from split_build import ROOT, Builder, clang_path, runtime_links
from standalone import build

compiler = ROOT / "target/debug/naxus"


def check_case(folder, name, body, expected, code=0, *, track=False):
    source = folder / "main.nx"
    source.write_text(body)
    ir, exe = folder / "async.ll", folder / "app"
    run([compiler, "compile", source, "-o", ir], check=True)
    run(["llvm-as", ir, "-o", os.devnull], check=True)
    assert "naxus_threads_" not in ir.read_text()
    links = runtime_links([ir])
    flags = []
    if track:
        ir.write_text(re.sub(r"@(malloc|calloc|aligned_alloc|realloc|free)\(",
                             r"@tracked_\1(", ir.read_text()))
        flags = ["-DNX_ALLOC_PROFILE", "-include", ROOT / "scripts/track-alloc.h",
                 ROOT / "scripts/track-alloc.c"]
    for opt in ("-O0", "-O2", "-O1"):
        sanitize = ["-fsanitize=address,undefined"] if opt == "-O1" else []
        run([clang_path(), ir, *links, *flags, *sanitize, opt, "-o", exe], check=True)
        def execute(at=0):
            p = run([exe], timeout=8, capture_output=True, text=True,
                    env={**os.environ, "NX_FAIL_AT": str(at)})
            assert p.returncode >= 0 and "Sanitizer" not in p.stderr and "runtime error:" not in p.stderr, p
            if track:
                assert "remaining=0 live=0" in p.stderr, p
            return p
        p = execute()
        assert (p.returncode, p.stdout.split()) == (code, expected.split()), (name,p)
        if track and opt == "-O1":
            for i in range(1, int(re.search(r"allocations=(\d+)", p.stderr)[1]) + 1):
                assert execute(i).returncode > 0
    print(name, "passed", flush=True)


with TemporaryDirectory(dir=ROOT / "target") as tmp:
    d = Path(tmp)
    check_case(d, "dynamic frame", """class App {
      async work(n:int): Future<int>{
        let v=n;
        for(let i=0;i<n;i=i+1){
          console.log(v); v=v+10;
          if(i==0){await Task.yield();}else{await Task.yield();await Task.yield();}
        }
        return v;
      }
      async run(){let xs=new List<int>{};
        let empty=await Task.all(xs.map(x=>this.work(x)));
        console.log(empty.length());
        xs.add(3);xs.add(1);xs.add(2);xs.add(0);
        let results=await Task.all(xs.map(x=>this.work(x)));
        console.log(results[0]);console.log(results[1]);console.log(results[2]);console.log(results[3]);return 0.0;}
    }""","0 3 1 2 13 12 23 33 11 22 0",track=True)
    check_case(d,"nested queues", """class App {
      async leaf(n:int):Future<int>{console.log(n);await Task.yield();console.log(n+10);return n;}
      async pair(n:int):Future<int>{
        let [x,y]=await Task.all([this.leaf(n),this.leaf(n+1)]);
        return x+y;
      }
      async run(){let [a,b]=await Task.all([this.pair(1),this.pair(3)]);console.log(a);console.log(b);return 0.0;}
    }""","1 3 2 4 11 12 13 14 3 7")
    check_case(d,"nested spawn", """class App{
      async leaf(n:int):Future<int>{console.log(n);await Task.yield();return n;}
      async pair(n:int):Future<int>{let x=Task.spawn(this.leaf(n));let y=Task.spawn(this.leaf(n+1));let a=await x;let b=await y;return a+b;}
      async run(){let [a,b]=await Task.all([this.pair(1),this.pair(3)]);console.log(a+b);return 0.0;}
    }""","1 3 2 4 10")
    check_case(d,"dynamic scalars", """class App{
      async child(n:int):Future<double>{let v=double(n);let ok=n==2;await Task.yield();if(ok){return v+1.0;}return v+2.0;}
      async run(){let xs=new List<int>{};xs.add(2);xs.add(5);let values=await Task.all(xs.map(x=>this.child(x)));return values[0]+values[1];}
    }""","",10,track=True)
    (d/"failed.nx").write_text("struct Failed { id:int; }")
    check_case(d,"nested failure", """import { Failed } from './failed.nx';
    class App{
      fail(n:int){if(n==1){throw new Failed{id:n};}return n;}
      async leaf(n:int):Future<int>{let xs=new List<int>{};xs.add(n);await Task.yield();return this.fail(xs[0]);}
      async pair(n:int):Future<int>{let [x,y]=await Task.all([this.leaf(n),this.leaf(n+1)]);return x+y;}
      async run(){let [a,b]=await Task.all([this.pair(1),this.pair(3)]);return double(a+b);}
    }""","",1,track=True)
    check_case(d,"dynamic failure", """import { Failed } from './failed.nx';
    class App{
      fail(n:int){if(n==1){throw new Failed{id:n};}return n;}
      async leaf(n:int):Future<int>{let v=n;await Task.yield();return this.fail(v);}
      async run(){let xs=new List<int>{};xs.add(1);xs.add(2);let values=await Task.all(xs.map(x=>this.leaf(x)));return 0.0;}
    }""","",1,track=True)
    check_case(d,"loop exit", """class App{
      async child(n:int):Future<int>{
        for(let i=0;i<n;i=i+1){await Task.yield();if(i==1){return n+10;}console.log(n);}
        return n;
      }
      async run(){let xs=new List<int>{};xs.add(1);xs.add(3);
        let values=await Task.all(xs.map(x=>this.child(x)));
        let [a,b]=await Task.all([this.child(3),this.child(1)]);
        console.log(values[0]);console.log(values[1]);console.log(a);console.log(b);return 0.0;}
    }""","1 3 3 1 1 13 13 1",track=True)
    check_case(d,"parked parent", """class App{
      async child(n:int):Future<int>{for(let i=0;i<n;i=i+1){await Task.yield();}console.log(n);return n;}
      async run(){let a=Task.spawn(this.child(2));let b=Task.spawn(this.child(5));let c=Task.spawn(this.child(1));
        let x=await a;console.log(x+10);let y=await b;let z=await c;console.log(y+z);return 0.0;}
    }""","1 2 12 5 6")
    assert ".park." in (d/"async.ll").read_text() and ".wake:" in (d/"async.ll").read_text()
    check_case(d, "shared task body", """class App {
      async work(n:int):Future<int> {
        let v=n;
        for(let i=0;i<n;i=i+1){console.log(v);v=v+10;await Task.yield();}
        return v;
      }
      async run(){let [a,b,c,d]=await Task.all([this.work(3),this.work(1),this.work(2),this.work(0)]);
        console.log(a);console.log(b);console.log(c);console.log(d);return 0.0;}
    }""","3 1 2 13 12 23 33 11 22 0")
    assert ".lanes = alloca" in (d/"async.ll").read_text()
    # Five lanes and 52 resumptions need more than 256 distinct queue items.
    steps = "v=v+1;await Task.yield();" * 52
    check_case(d, "wide queue", """class App {
      async work(n:int):Future<int>{let v=n;""" + steps + """return v;}
      async run(){let [a,b,c,d,e]=await Task.all([this.work(0),this.work(1),this.work(2),this.work(3),this.work(4)]);
        console.log(a);console.log(b);console.log(c);console.log(d);console.log(e);return 0.0;}
    }""","52 53 54 55 56")
    assert ".queue = alloca [5 x i32]" in (d/"async.ll").read_text()
    check_case(d, "owned parent", """class App {
      async slow(){let v=new List<int>{};v.add(4);await Task.yield();await Task.yield();return v;}
      async fast(){let v=new List<int>{};v.add(2);return v;}
      async run(){let a=Task.spawn(this.slow());let b=Task.spawn(this.fast());
        let v=await b;console.log(v[0]);let w=await a;console.log(w[0]);return 0.0;}
    }""","2 4",track=True)
    check_case(d, "dynamic list", """class App {
      async work(n:int): Future<int>{console.log(n); await Task.yield(); console.log(n+2); return n*10;}
      async run(){let xs=new List<int>{};let empty=await Task.all(xs.map(x=>this.work(x)));
        console.log(empty.length()); xs.add(1);xs.add(2);
        let values=await Task.all(xs.map(x=>this.work(x)));
        console.log(values[0]+values[1]);return 0.0;}
    }""","0 1 2 3 4 30",track=True)
    (d/"trace.nx").write_text("""import { Interceptor } from 'stdlib/di/interceptor';
    @Interceptor() class Trace {
      before():void{console.log(0);} after():void{console.log(9);}
    }""")
    check_case(d, "interceptor", """import { UseInterceptor } from 'stdlib/di/use-interceptor';
    import { Trace } from './trace.nx';
    class App {
      constructor(private trace:Trace){}
      @UseInterceptor(Trace)
      async work(n:int):Future<int>{console.log(n); await Task.yield();console.log(n+2);return n;}
      async run(){await Task.all([this.work(1),this.work(2)]);return 0.0;}
    }""","0 1 0 2 3 9 4 9")
    check_case(d, "individual wait", """class App {
      async slow() { console.log(1); await Task.yield(); await Task.yield(); console.log(4); return 5; }
      async fast() { console.log(2); return 3; }
      async run() { let a=Task.spawn(this.slow()); let b=Task.spawn(this.fast());
        let v=await b; console.log(v); let x=await a; console.log(x); return 0.0; }
    }""", "1 2 3 4 5")
    check_case(d, "parent yield", """class App {
      async slow() { console.log(1); await Task.yield(); console.log(3); return 4; }
      async run() { let a=Task.spawn(this.slow()); await Task.yield();
        console.log(2); let x=await a; console.log(x); return 0.0; }
    }""", "1 2 3 4")
    check_case(d, "runtime closure", """type Op=(x:int)=>int;
    class App {
      apply(f:Op,n:int) {return f(n);}
      choose(flag:boolean) {let offset=2; let a:Op=x=>x+offset; let b:Op=x=>x*offset;
        let select=flag; let op:Op=select ? a : b; select=false; return this.apply(op,4);}
      run(){console.log(this.choose(true));console.log(this.choose(false));return 0.0;}
    }""","6 8")
    check_case(d, "early return", """class App {
      async work(n:int):Future<int>{console.log(n);await Task.yield();if(n==1){console.log(3);return 5;}console.log(4);return 6;}
      async run(){let [a,b]=await Task.all([this.work(1),this.work(2)]);console.log(a+b);return 0.0;}
    }""","1 2 3 4 11")
    example = ROOT / "examples/async/main.nx"
    check_case(d, "both forms", example.read_text(), "1 2 10 20 3 4 30 40 32 70")
    builder = Builder(compiler, d / "cache")
    for thin in (False, True):
        builder.build(example, d / "split", None, direct=True, thinlto=thin, opt="-O2")
        p = run([d / "split"], capture_output=True, check=True, text=True)
        assert p.stdout.split() == "1 2 10 20 3 4 30 40 32 70".split()
    check_case(d, "returned closures", """class App {
      make(n:int) { return (x:int) => x*n; }
      counter() { let i=0; return () => { i=i+1; return i; }; }
      run() { let f=this.make(4); let next=this.counter();
        console.log(f(2)); console.log(next()); console.log(next()); return 0.0; }
    }""", "8 1 2")
    check_case(d, "async arrow and spawn", """class App {
      async run() { let d=1;
        let f=async (n:int) => { console.log(n); await Task.yield(); return n+d; };
        let a=Task.spawn(f(1)); let b=Task.spawn(f(2));
        let y=await b; let x=await a; console.log(x+y); return 0.0; }
    }""", "1 2 5")
    check_case(d, "loop", """class App {
      async load(n:int) { let v=n; for(let i=0;i<3;i=i+1) {
        console.log(v); v=v+2; await Task.yield(); } return v; }
      async run() { let a=this.load(1); let b=this.load(2);
        let result=await Task.all({a,b}); console.log(result.a+result.b); return 0.0; }
    }""", "1 2 3 4 5 6 15")
    owned = """class App {
      async load(n:int): Future<List<int>> { let list=new List<int>{};
        list.add(n); await Task.yield(); list.add(n); return list; }
      async run() { let [a,b]=await Task.all([this.load(1),this.load(2)]);
        console.log(a[1]+b[0]); return 0.0; }
    }"""
    check_case(d, "owned results", owned, "3", track=True)
    (d/"failed.nx").write_text("struct Failed { id: int; }")
    check_case(d, "throw and discard", """import { Failed } from './failed.nx';
    class App {
      fail(n:int) { if (n==1) {throw new Failed { id:n };} return n; }
      async work(n:int) { let values=new List<int>{}; values.add(n);
        await Task.yield(); return this.fail(n); }
      async run() { await Task.all([this.work(1),this.work(2)]); return 0.0; }
    }""", "", 1, track=True)
    bare = """class App {
      async add(n:int) { let x=n+1; await Task.yield(); return x; }
      async pair(n:int):Future<int> { let [x,y]=await Task.all([this.add(n),this.add(n)]); return x+y; }
      async sum() { let [a,b]=await Task.all([this.pair(9),this.pair(10)]);
        return double(a+b); }
      run() { return Task.run(this.sum()); }
    }"""
    check_case(d, "sync entry", bare, "", 42)
    for opt in ("-O0", "-O2"):
        elf = d / "virt.elf"
        build(compiler, d/"main.nx", elf, "baremetal", opt, ["--runtime", "none", "--no-extern"])
        try:
            run(["qemu-system-aarch64", "-M", "virt", "-cpu", "cortex-a53", "-nographic",
                 "-monitor", "none", "-kernel", elf], capture_output=True, timeout=2, check=True)
        except TimeoutExpired as e:
            assert e.stdout == b"!", e.stdout
        else:
            raise AssertionError("expected wfe")
    print("AArch64 virt passed")
