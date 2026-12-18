"""Lexical reactive delivery, including error paths and standalone LLVM output."""
import os
import re
import shutil
from subprocess import TimeoutExpired
from standalone import BOARD, build
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from split_build import ROOT, Builder, clang_path, runtime_links


def app(body):
    return "class App { run() { " + body + " return 0.0; } }"


def compile_case(code, *options, reject=None, events=False, threads=False):
    source.write_text(code)
    p = run([ROOT/"target/debug/naxus", "compile", source, *options, "-o", ir],
            capture_output=True, text=True, timeout=20)
    if reject:
        assert p.returncode and reject in p.stderr and "panicked" not in p.stderr, (code, p)
        return
    assert not p.returncode, (code, p.stderr)
    run(["llvm-as", ir, "-o", os.devnull], check=True)
    assert ("@nx_async_" in ir.read_text()) == events
    assert ("@naxus_threads_" in ir.read_text()) == threads


def case(code, expected, **features):
    compile_case(code, **features)
    for flags in (["-O2"], ["-O1", "-fsanitize=address,undefined"]):
        run([clang_path(), *flags, "-Wno-override-module", ir, *runtime_links([ir]),
             "-o", exe], check=True)
        p = run([exe], text=True, capture_output=True, timeout=5, check=True)
        assert not p.stderr and p.stdout.split() == expected.split(), (code, p)


with TemporaryDirectory(dir=ROOT/"target") as tmp:
    source, ir, exe = (Path(tmp)/n for n in ("main.nx", "main.ll", "app"))
    case((ROOT/"examples/reactive/main.nx").read_text(), "1 10 20")
    start = "let s=new Subject<int>();"
    case(app(start+"""
      let a=s.asObservable().subscribe(x=>console.log(x));
      let b=a;
      if(true){s.subscribe(x=>console.log(x*10));s.next(1);}
      s.next(2);b.unsubscribe();b.unsubscribe();s.next(3);
      for(let i=0;i<3;i=i+1){s.subscribe(x=>console.log(x+i));s.next(10);}
      s.next(4);
    """), "1 10 2 10 11 12")
    case(app(start+"""
      let n=3;let p=s.filter(x=>x>0).map(x=>x*n).take(2);n=9;
      p.subscribe({next:x=>console.log(x),complete:()=>console.log(99)});
      s.subscribe((x,sub)=>{console.log(x);sub.unsubscribe();});
      s.next(0);s.next(1);
      p.subscribe(x=>console.log(x+10));s.next(2);s.next(3);
      s.complete();s.next(4);s.complete();
      s.subscribe({complete:()=>console.log(42)});
    """), "0 3 6 99 16 19 42")
    case(app(start+"""
      s.take(0).subscribe({next:x=>console.log(x),complete:()=>console.log(9)});
      s.take(1).filter(x=>x>0).subscribe({next:x=>console.log(x),complete:()=>console.log(7)});
      s.next(0);s.next(1);s.complete();
    """), "9 7")
    case(app("""let s=new Subject<string>();let a="a"+"b";
      s.subscribe(x=>console.log(a+x));s.next("c");s.complete();"""), "abc")
    source.with_name("user.nx").write_text("struct User { name: string; id: int; }")
    case("""import { User } from './user.nx';
class App {
 run(){
 let users=new Subject<User>();
 users.subscribe(u=>console.log(u.name));
 users.subscribe(u=>console.log(u.id));
 let user=new User{name:"A",id:42};
 users.next(user);console.log(user.name);
 let rows=new List<int>{};rows.add(123);
 let s=new Subject<List<int>>();
 s.subscribe(xs=>console.log(xs[0]));
 s.subscribe(xs=>console.log(xs.length()));
 s.next(rows);rows.add(4);s.next(rows);
 return 0.0;
 }}
""", "A 42 A 123 1 123 2")
    case("""class App {run(){
 let a=new Subject<int>();let b=new Subject<int>();
 Observable.merge(a,b).take(3).subscribe(x=>console.log(x));
 Observable.combineLatest({a,b}).subscribe(({a,b})=>console.log(a*10+b));
 Observable.combineLatest([a,b]).subscribe(([x,y])=>console.log(x+y));
 a.next(1);b.next(2);a.next(3);b.next(4);
 return 0.0;
}}
""", "1 2 12 3 3 32 5 34 7")
    case("""import { ReactiveError } from 'stdlib/reactive/reactive-error';
class App { run(){
let s=new Subject<int>();
s.subscribe({next:x=>console.log(x),error:e=>console.log(e.code),complete:()=>console.log(100)});
s.next(2);
s.error(new ReactiveError {code:42});
s.subscribe({error:e=>console.log(e.code+1)});
s.next(4);
s.complete();return 0.0;
}}
""", "2 42 43")
    case(app(start+"""s.distinctUntilChanged().subscribe(x=>console.log(x));
      s.next(0);s.next(0);s.next(1);s.next(1);s.next(0);"""), "0 1 0")
    asynchronous = (ROOT/"examples/reactive-async/main.nx").read_text()
    case(asynchronous, "8 10")
    compile_case(asynchronous.replace("updates.concatMap", "let sub=updates.concatMap")
                 .replace("await updates.nextAsync(id)", "let moved=sub"), reject="子ブロック")
    case(asynchronous.replace("concatMap(x => this.load(x))","mergeMap(x => this.load(x), 1)"), "8 10")
    compile_case(asynchronous.replace("await updates.nextAsync(id)", "updates.next(4)"),reject="nextAsync")
    buffered = """class App {
      async save(x:int):Future<int>{await Task.yield();console.log(x);return x;}
      async run(){
        let s=new Subject<int>();
        let sub=s.subscribeAsync(x=>this.save(x),{capacity:2,overflow:Overflow.DropOldest});
        s.next(1);s.next(2);s.next(3);await sub.join();
        s.next(4);s.complete();return 0.0;
      }
    }"""
    case(buffered, "2 3 4")
    case(buffered.replace("DropOldest","DropNewest"), "1 2 4")
    case(buffered.replace("DropOldest","Latest"), "3 4")
    case(buffered.replace("await sub.join()", "await sub.unsubscribeAsync()"), "")
    compile_case(buffered.replace("DropOldest","Wait"),reject="nextAsync")
    case(buffered.replace("DropOldest","Wait").replace("s.next(", "await s.nextAsync("), "1 2 3 4")
    case("""class App {
 async load(x:int):Future<int>{
  for(let i=0;i<x;i=i+1){await Task.yield();}
  return x*3;
 }
 async run(){
 let s=new Subject<int>();
 let sub=s.mergeMap(x=>this.load(x),3).subscribe(x=>console.log(x));
 for(let i=5;i>0;i=i-1){await s.nextAsync(i);}
 s.complete();
 return 0.0;
 }}
""", "9 12 15 3 6")
    case("""class App {
 async load(x:int):Future<int>{
  for(let i=0;i<x;i=i+1){await Task.yield();}
  console.log(x*3);return x*3;
 }
 async run(){
 let s=new Subject<int>();
 let sub=s.subscribeAsync(x=>this.load(x),{capacity:5,concurrency:3,overflow:Overflow.DropOldest});
 for(let i=5;i>0;i=i-1){s.next(i);}
 s.complete();
 return 0.0;
 }}
""", "9 12 15 3 6")
    case((ROOT/"examples/reactive-window/main.nx").read_text(), "20 80")
    window = """class App {
      async load(x:int):Future<int>{
        console.log(x);
        await Task.sleep(x);
        return x*10;
      }
      async run(){
        let s=new Subject<int>();
        let sub=s.mergeMap(x=>this.load(x),2).subscribe(x=>console.log(x));
        await s.nextAsync(100);
        await s.nextAsync(2);
        await s.nextAsync(3);
        s.complete();
        return 0.0;
      }
    }"""
    case(window, "100 2 20 3 30 1000", events=True)
    case(window.replace(",2).subscribe",").subscribe").replace("mergeMap","switchMap"),
         "100 2 3 30", events=True)
    case(window.replace("s.complete()", "await sub.unsubscribeAsync();s.complete()"),
         "100 2 20 3", events=True)
    case(window.replace(".subscribe(", ".take(1).subscribe("), "100 2 20", events=True)
    case("""class App {async run(){
      let s=new Subject<int>();
      let d=s.debounce(20).subscribe(x=>console.log(x));
      s.throttle(20).subscribe(x=>console.log(10*x));
      s.next(1);s.next(2);await d.join();s.next(3);s.complete();
      return 0.0;
    }}""", "10 2 30 3",events=True)
    case("""class App {async run(){
      let s=new Subject<int>();
      let xs=s.toAsyncStream({capacity:2,overflow:Overflow.DropOldest});
      s.next(1);s.next(2);s.next(3);s.complete();
      for await(let x of xs){await Task.yield();console.log(x);break;}
      for await(let y of xs){console.log(y*10);}
      return 0.0;
    }}""", "2 30")
    case(app(start+"""
      let c=new Channel<int>(1);
      s.subscribe(x=>console.log(x));
      Thread.scope(scope=>{
        let job=scope.spawn(()=>{c.send(1);c.send(2);});
        s.nextFrom(c);s.nextFrom(c);
      });
    """),"1 2",threads=True)
    for t, arg, expect in [("double","2.5","2.5"),("boolean","true","1"),
                           ("string",'"abc"',"abc"),("int","7","7")]:
        source.with_name("bus.nx").write_text("""class Bus {
          private s=new Subject<TYPE>({arena: 4});
          stream():Observable<TYPE>{return this.s;}
          async publish(x:TYPE):Future<void>{await this.s.nextAsync(x);}
        }""".replace("TYPE",t))
        call = "if(x){console.log(1);}" if t=="boolean" else "console.log(x);"
        typed = """import { Bus } from './bus.nx';
        class App {
          constructor(private bus:Bus){}
          async record(x:TYPE):Future<void>{await Task.sleep(1);LOG}
          async run(){
            this.bus.stream().subscribeAsync(this,x=>this.record(x));
            await this.bus.publish(VALUE);
            return 0.0;
          }
        }""".replace("TYPE",t).replace("VALUE",arg).replace("LOG",call)
        case(typed,expect,events=True)
    compile_case(typed.replace("record(x:int)","record(x:double)"),reject="handler")
    compile_case(app("let s=new Subject<int>({arena:4});"),reject="Provider")
    print("Rolling concurrency, cancellation, time, stream, thread bridge and typed DI passed")
    for body, message in [
        ("let rows=new List<int>{};s.subscribe(x=>rows.add(x));", "読み取り専用"),
        ("let rows=new Subject<List<int>>();rows.subscribe(l=>l.add(2));","読み取り専用"),
        ("let o:Observable<int> =s;o.next(1);", "購読専用"),
        ("let a=s.subscribe(x=>console.log(x));let b=a;a.unsubscribe();", "移動済み"),
        ("s.subscribe(x=>s.next(x));", "再入"),
        ("let x=2;s.subscribe(y=>{x=y;});", "読み取り専用"),
        ("s.subscribe(x=>console.log(missing));", "missing"),
        ("s.subscribe(async x=>console.log(x));", "同期"),
        ("let a=s.subscribe(x=>console.log(x));if(true){let b=a;}", "子ブロック"),
        ("let t=Subject.fixed<int>(1);t.subscribe(x=>console.log(x));t.subscribe(x=>console.log(x));", "容量"),
    ]:
        compile_case(app(start+body), reject=message)
    compile_case("class App { unused(){"+start+"let o=s.asObservable();o.complete();}run(){return 0.0;}}",
                 reject="購読専用")
    compile_case(app("let s=Subject.fixed<int>(1);s.subscribe((x,u)=>u.unsubscribe());s.next(1);"),
                 "--entry", "host", "--runtime", "none", "--no-extern")
    print("M23 lexical multicast passed")

    run([clang_path(), "-O1", "-fsanitize=address,undefined", ROOT/"scripts/test-reactive.c",
         "-o", exe], check=True)
    run([exe], check=True, timeout=5)
    project = ROOT/"examples/reactive-di"
    for path in project.glob("*.nx"):
        shutil.copyfile(path, source.with_name(path.name))
    expected = "1 2 20 3 30 30 4 40 5"
    case((project/"main.nx").read_text(), expected)
    assert "@nx_rx_bind" in ir.read_text()
    compiler = ROOT/"target/debug/naxus"
    builder = Builder(compiler, Path(tmp)/"cache")
    for thin in (False, True):
        builder.build(source, exe, None, direct=True, thinlto=thin, opt="-O2")
        assert run([exe], check=True, text=True, capture_output=True).stdout.split() == expected.split()
    def profile(at):
        p = run([exe], capture_output=True, text=True, timeout=5, env={**os.environ, "NX_FAIL_AT":str(at)})
        assert p.returncode in (0, 1) and "remaining=0 live=0" in p.stderr, p
        assert "Sanitizer" not in p.stderr and "runtime error:" not in p.stderr, p
        return p
    def tracked():
        ir.write_text(re.sub(r"@(malloc|calloc|aligned_alloc|realloc|free)\(", r"@tracked_\1(", ir.read_text()))
        run([clang_path(), "-O1", "-fsanitize=address,undefined", "-DNX_ALLOC_PROFILE", "-include",
             ROOT/"scripts/track-alloc.h", ROOT/"scripts/track-alloc.c", ir, *runtime_links([ir]),
             "-o", exe], check=True)
    def fail_each():
        tracked()
        first = profile(0)
        assert first.stdout.split() == expected.split()
        for i in range(1, 1 + int(re.search(r"allocations=(\d+)", first.stderr)[1])):
            assert profile(i).returncode == 1
    fail_each()
    events_file = source.with_name("events.nx")
    for n in (3,2):
        events_file.write_text((project/"events.nx").read_text().replace(
            "Subject<int>()", "Subject<int>({arena: %d})" % n))
        compile_case((project/"main.nx").read_text())
        assert "@naxus_arena_new" in ir.read_text()
        if n==3:
            fail_each()
        else:
            tracked()
            assert profile(0).returncode == 1
    print("Bounded arena and injection passed")
    print("Provider shutdown, scope teardown, split builds and failure injection passed")
    for path in BOARD.glob("*.nx"):
        shutil.copyfile(path, source.with_name(path.name))
    source.write_text(source.read_text().replace('this.uart.write("Hello Naxus");', '''
      let s=Subject.fixed<int>(1);
      s.subscribe(x=>{if(x==42){this.uart.write("Hello Naxus");}});
      s.next(42);s.complete();s.next(42);'''))
    elf = Path(tmp)/"virt.elf"
    build(compiler, source, elf, "baremetal", "-O2", [])
    try:
        run(["qemu-system-aarch64","-M","virt","-cpu","cortex-a53","-nographic","-monitor",
             "none","-kernel",elf],capture_output=True,timeout=2,check=True)
    except TimeoutExpired as e:
        assert e.stdout == b"Hello Naxus!", e.stdout
    else:
        raise AssertionError("expected CPU to wait")
    print("AArch64 reactive UART passed")
