"""Run the self-hosted subscription and bounded stream contract."""
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SDK = Path(sys.argv[1]).resolve()
DRIVER = SDK / "bin/naxus-compiler"


def structure(queue):
    # The request adapter may lend storage and cancel it. It may not
    # observe occupancy or advance a reader to make room for a writer.
    body = re.sub(r"/\*.*?\*/|//[^\n]*", "", queue, flags=re.S)
    assert not re.search(r"\b(?:count|first|head|tail|full|shift|overflow)\b", body)
    assert not re.search(r"words\s*\[\s*[12]\s*\]", body)
    assert "%" not in body


def verify_structure():
    queue = (ROOT / "runtime/naxus_service_queue.c").read_text()
    structure(queue)
    for old in ("if (q->count == q->capacity) { q->first++; q->count--; }",
                "if (q->words[2] == q->words[0]) q->words[1]++;"):
        try:
            structure(queue.replace("q->words[0] = capacity;", old))
        except AssertionError:
            continue
        raise AssertionError("Web overflow mutation escaped")
    for file in ("semantic/application/service-body", "semantic/body/concurrency/stream-options",
                 "codegen/llvm/stream-queue"):
        source = (ROOT / f"src/{file}.nx").read_text()
        assert "from '@naxus/reactive'" in source
        assert not any(word in source for word in ("DropOldest", "DropNewest", "Latest", '"Wait"'))
    for file in ("semantic/application/service-calls", "codegen/llvm/application-emitter"):
        source = (ROOT / f"src/{file}.nx").read_text()
        assert "DropOldest" not in source and "DropNewest" not in source
        assert "queue:" in source and "rx.offer." not in source
    for file in ("codegen/llvm/local-events", "codegen/llvm/scoped-observers",
                 "codegen/llvm/fixed-observers", "codegen/llvm/terminal-events", "codegen/js/js-emitter"):
        assert "from '@naxus/reactive'" in (ROOT / f"src/{file}.nx").read_text()
    channel = (ROOT / "runtime/js/nxChannel.mjs").read_text()
    assert channel.count("nxDeliver(handlers, value);") == 1 and "handlers.has(" not in channel
    print("Shared owner, Web overflow mutations OK")


def app(body):
    return "class App { async run() { let s = new Subject<int>(); " + body + " return 0.0; } }"


def stream(mode, prefix="", suffix=""):
    return app(f"""let xs = s{prefix}.toAsyncStream({{capacity: 2, overflow: Overflow.{mode}}});
        s.next(1); s.next(2); s.next(3); s.complete(); s.next(4);
        for await (let item of xs) {{ console.log(item); }}
        {suffix}""")


def instrument(work, release):
    # Match the SDK archive boundaries. Compile a separate copy of the
    # runtime so instrumentation cannot affect a later conformance run.
    cc = ["/usr/bin/clang", "-Wno-override-module", "-O2" if release else "-O0",
          "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    profile = ["-DNX_ALLOC_PROFILE", "-include", ROOT / "scripts/track-alloc.h"]
    sources = [SDK / "runtime" / ("naxus_" + name) for name in
               ("rt.c", "list.c", "tasks.c", "switch.S", "reactive.c", "observers.c")]
    sources.append(ROOT / "scripts/track-alloc.c")
    subprocess.run([*cc, *profile, "-c", *sources], cwd=work, check=True)
    subprocess.run([*cc, *profile, ROOT / "scripts/test-reactive.c", work / "track-alloc.o",
                    "-o", work / "slots"], cwd=work, check=True)
    verify_live([work / "slots"], work, 0, "")
    return [*cc, *(work / (item.stem + ".o") for item in sources)]


def verify_live(cmd, work, status, expected):
    result = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=10)
    assert result.returncode == status and result.stdout.split() == expected.split(), result
    assert "remaining=0 live=0" in result.stderr and "Sanitizer" not in result.stderr, result
    return int(re.search(r"allocations=(\d+)", result.stderr)[1])


def run(work, release):
    main = work / "main.nx"
    cases = 0
    allocations = []
    flags = instrument(work, release)

    def test(source, expected=None, status=0, track=False):
        nonlocal cases
        cases += 1
        main.write_text(source)
        out = work / str(cases)
        cmd = [DRIVER, "build", main, SDK, out]
        if release:
            cmd.append("--release")
        p = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=30)
        if expected is None:
            assert p.returncode == 1 and not (out / "main.ll").exists(), (source, p)
            return ""
        assert p.returncode == 0, (source, p)
        p = subprocess.run([out / "naxus"], cwd=work, capture_output=True, text=True, timeout=5)
        assert p.returncode == status and p.stdout.split() == expected.split(), (source, p)
        ir = (out / "main.ll").read_text()
        if track:
            tracked = work / "tracked.ll"
            tracked.write_text(re.sub(r"@(malloc|calloc|aligned_alloc|realloc|free)\(", r"@tracked_\1(", ir))
            subprocess.run([*flags, tracked, "-o", work / "tracked"], cwd=work, check=True)
            calls = verify_live([work / "tracked"], work, status, expected)
            allocations.append(calls)
            if track == "static":
                assert calls == 0, (source, calls)
        return ir

    for name, expected in (("DropOldest", "2 3"), ("DropNewest", "1 2"), ("Latest", "3")):
        ir = test(stream(name), expected, track="static")
        assert "@nx_observe" not in ir and "@nx_tasks_new" not in ir and "alloca { [4 x i64]" in ir
    test(stream("DropOldest", ".asObservable()"), "2 3")
    test(stream("Wait"))
    for value in ("0", "1025", '"2"', "true"):
        test(stream("DropOldest").replace("capacity: 2", "capacity: " + value))
    test(stream("DropOldest").replace("Overflow.", "Pretend."))
    test(stream("DropOldest").replace("s.toAsyncStream", "s.map(x => x).toAsyncStream"))
    test(app("let v = s.asObservable(); v.next(9);"))
    test(app("let v: Observable<int> = s; v.next(9);"))
    test(app("let v = s.asObservable(); v.complete();"))
    test(app("let a = s.subscribe(x => console.log(x)); s.subscribe(x => a.unsubscribe());"))
    test(app("s.subscribe((x, sub) => sub.join());"))
    test(app("let a = s.subscribe(x => console.log(x)); let b = a; a.unsubscribe();"))
    test(app("let a = s.subscribe(x => console.log(x)); let b = a; b.unsubscribe(); b.unsubscribe(); s.next(1);"), "")
    test(app("if (true) { s.subscribe(x => console.log(x)); s.next(1); } s.next(2);"), "1")
    test(app("for (let i = 0; i < 3; i = i + 1) { s.subscribe(x => console.log(x)); s.next(i); } s.next(4);"), "0 1 2")
    test(app("""let xs = s.toAsyncStream({capacity: 2, overflow: Overflow.DropOldest});
        for (let i = 1; i < 8; i = i + 1) { s.next(i); }
        for await (let a of xs) { console.log(a); }
        s.next(8); s.complete(); s.complete();
        for await (let b of xs) { console.log(b); }"""), "6 7 8")
    reader = """let xs = s.toAsyncStream({capacity: 2, overflow: Overflow.DropOldest});
        s.next(1); s.next(2); s.next(3);s.complete();
        for await (let a of xs) { console.log(a); break; }
        console.log(100);
        for await (let b of xs) { console.log(b); }"""
    test(app(reader), "2 100 3")
    test(app(reader.replace("console.log(a)", "await Task.yield(); console.log(a)")), "2 100 3")
    test(app(reader.replace("break;", "for await (let b of xs) { console.log(b); }")))
    test(app("let a = s.subscribe(x => console.log(x)); if (true) { let b = a; }"))
    test(app("if (true) { let a = s.subscribe(x => console.log(x)); let b = a; b.unsubscribe(); s.next(2); }"), "")
    buffered = """class App {
      async save(x:int):Future<int>{await Task.yield();console.log(x);return x;}
      async run(){
        let s=new Subject<int>();
        let sub=s.subscribeAsync(x=>this.save(x),{capacity:2,overflow:Overflow.DropOldest});
        s.next(1);s.next(2);s.next(3);await sub.join();
        s.next(4);s.complete();return 0.0;
      }
    }"""
    test(buffered, "2 3 4", track=True)
    test(buffered.replace("this.save(x)", "console.log(x)"))
    test(buffered.replace("capacity:2", "capacity:2,concurrency:3"))
    test(buffered.replace("capacity:2", "capacity:2,concurrency:0"))
    test(buffered.replace(",overflow:Overflow.DropOldest", ""))
    test(buffered.replace("DropOldest","DropNewest"), "1 2 4")
    test(buffered.replace("DropOldest","Latest"), "3 4")
    test(buffered.replace("await sub.join()", "await sub.unsubscribeAsync()"), "")
    test(buffered.replace("await sub.join()", "sub.join()"))
    test(buffered.replace("DropOldest","Wait").replace("s.next(", "s.nextAsync("))
    test(buffered.replace("DropOldest","Wait"))
    test(buffered.replace("DropOldest","Wait").replace("s.next(", "await s.nextAsync("), "1 2 3 4")
    test(buffered.replace("DropOldest", "Error"))
    imports = "import { ReactiveError } from '@naxus/reactive';\n"
    for dynamic in ("", "for (let i=0;i<1;i=i+1) { s.next(0); }"):
        test(app(dynamic + """s.subscribe((x, sub) => {console.log(x);sub.unsubscribe();sub.unsubscribe();});
              s.subscribe(x => console.log(x*10)); s.next(1); s.next(2); s.complete();"""), "1 10 20", track=True)
        test(app(dynamic + """s.subscribe((x, sub) => sub.unsubscribe());
              s.subscribe(x => console.log(x)); s.next(1); s.next(2); s.complete();"""), "1 2")
        test(imports + app(dynamic + """
           s.subscribe({next:x=>console.log(x),error:e=>console.log(e.code),complete:()=>console.log(100)});
           s.next(2);
           s.error(new ReactiveError {code:42});
           s.subscribe({error:e=>console.log(e.code+1)});
           s.next(4); s.complete();"""), "2 42 43")
        test(app(dynamic + """
           s.subscribe({complete:()=>console.log(1)});
           let a=s.subscribe({complete:()=>console.log(2)}); a.unsubscribe();
           s.subscribe({complete:()=>console.log(3)});
           s.complete(); s.complete();
           s.subscribe({complete:()=>console.log(4)});"""), "1 3 4")
        test(imports + app(dynamic + "s.error(new ReactiveError {code:2}); s.next(3);"), "", 1)
        test(app(dynamic + """s.map(x => 10 / x).subscribe(x => console.log(x));
            s.subscribe(x => console.log(x)); s.next(0);"""), "", 1)
    test(imports + stream("Error"), "", 1)
    test(imports + stream("Error").replace(", overflow: Overflow.Error", ""), "", 1)
    test(imports + stream("Error").replace("s.next(3);", ""), "1 2")
    test(imports + app("s.subscribe({error:e=>console.log(e.code)}); s.complete();"), "")
    test(app("s.subscribe({complete:x=>console.log(x)});"))
    test(app("s.subscribe({next:x=>console.log(x),next:y=>console.log(y)});"))
    test(imports + buffered.replace("DropOldest", "Error"), "", 1, track=True)
    mixed = buffered.replace("s.next(1);", """s.subscribe({complete:()=>console.log(99),error:e=>console.log(e.code)});
        s.next(1);""")
    test(imports + mixed, "2 3 99 4", track=True)
    test(imports + mixed.replace("s.complete();", "s.error(new ReactiveError {code:42});"), "2 3 42", track=True)
    test(imports + mixed.replace("s.next(4);s.complete();", "s.complete();s.complete();"), "2 3 99")
    test("""class App {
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
      }
    }""", "9 12 15 3 6")
    examples = ROOT / "examples"
    ir = test((examples / "reactive/main.nx").read_text(), "1 10 20", track="static")
    assert "call i1 @deliver" in ir and "@nx_observe" not in ir
    asynchronous = (examples / "reactive-async/main.nx").read_text()
    test(asynchronous, "8 10")
    test(asynchronous.replace("await updates.nextAsync(id)", "updates.next(id)"))
    test((examples / "reactive-window/main.nx").read_text(), "20 80")
    dynamic = (examples / "reactive-window/main.nx").read_text().replace(
        "await ids.nextAsync(5)", "let n = 5; await ids.nextAsync(n)")
    order = (examples / "reactive-window/main.nx").read_text().replace(
        "x => this.record(x)", "x => console.log(x + 100)")
    test(order, "110 20 120 150 0")
    test(order.replace("nextAsync(5)", "nextAsync(2 + 3)"), "110 20 120 150 0")
    test(dynamic, "20 80")
    test(dynamic.replace("await ids.nextAsync(n)", "ids.next(n)"))
    test(dynamic.replace("await Task.yield();", "await Task.sleep(0);"), "20 80")
    test(dynamic.replace("ids.switchMap", "let sub = ids.switchMap").replace(
        "ids.complete();", "await sub.unsubscribeAsync(); sub.unsubscribe(); ids.complete();"), "80", track=True)
    # Start a real suspended timer, cancel only its subscription, and
    # ensure that completion never releases that result to its sink.
    timed = """class App {
      async load(x:int):Future<int>{
        console.log(x);
        await Task.sleep(x);
        return x*10;
      }
      async run(){
        let s=new Subject<int>();
        let sub=s.mergeMap(x=>this.load(x),2).subscribe(x=>console.log(x));
        await s.nextAsync(10000);
        await s.nextAsync(2);
        await s.nextAsync(3);
        await sub.unsubscribeAsync();
        s.complete();
        return 0.0;
      }
    }"""
    test(timed, "10000 2 20 3", track=True)
    test(timed.replace("await sub.unsubscribeAsync();", "sub.unsubscribe();"), "10000 2 20 3")
    switch = timed.replace("mergeMap(x=>this.load(x),2)", "switchMap(x=>this.load(x))").replace(
        "await sub.unsubscribeAsync();", "")
    test(switch, "10000 2 3 30", track=True)
    test(switch.replace("await s.nextAsync(10000);", "").replace("await s.nextAsync(2);", ""),
         "3 30", track=True)
    assert allocations[-2] == allocations[-1], allocations[-2:]
    # Reuse a suspended stack, then retire it synchronously and admit
    # another suspended job on the same subscription.
    immediate = switch.replace("await Task.sleep(x);", "if (x == 2) { return 20; } await Task.sleep(x);")
    test(immediate, "10000 2 20 3 30", track=True)
    test(switch.replace("s.complete();", "await sub.unsubscribeAsync(); s.complete();"), "10000 2 3", track=True)
    (work / "errors.nx").write_text("""import { Interceptor } from '@naxus/di/interceptor';
import { ReactiveError } from '@naxus/reactive';
@Interceptor()
class Errors {
  error(e: ReactiveError): double { console.log(e.code); return 7.0; }
}
""")

    def caught(body):
        return """import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Errors } from './errors.nx';
""" + body.replace("class App {", "class App { constructor(private errors: Errors) {} ").replace(
            "async run()", "@UseInterceptor(Errors) async run()")

    test(caught(imports + stream("Error")), "1", 7)
    test(caught(imports + buffered.replace("DropOldest", "Error")), "1", 7)
    test(caught(imports + app("s.error(new ReactiveError {code:42});")), "42", 7)
    for item in (examples / "reactive-di").glob("*.nx"):
        if item.name != "main.nx":
            shutil.copy2(item, work / item.name)
    owner = (examples / "reactive-di/main.nx").read_text()
    test(owner, "1 2 20 3 30 30 4 40 5")
    listener = work / "listener.nx"
    source = listener.read_text()
    listener.write_text(source.replace("this.events.updated()", "let handle = this.events.updated()"))
    test(owner)
    listener.write_text(source.replace("subscribe(this,", "subscribe(this.events,"))
    test(owner)
    listener.write_text(source)
    # The subscription is written in a base method. The second scope must
    # increase its own counter, then leave the outer instance attached.
    (work / "base-listener.nx").write_text("""import { Events } from './events.nx';
class BaseListener {
  constructor(private events: Events) {}
  listen(): void { this.events.updated().subscribe(this, x => this.record(x)); }
  record(x: int): void { console.log(x * 100); }
}
""")
    listener.write_text("""import { Scoped } from '@naxus/di/scoped';
import { RequestScope } from './request-scope.nx';
import { BaseListener } from './base-listener.nx';
@Scoped(RequestScope)
class Listener extends BaseListener {
  private seen: int;
  override record(x: int): void {
    this.seen = this.seen + 1;
    console.log(x * 10 + this.seen);
  }
}
""")
    ir = test(owner, "1 2 21 3 32 31 4 43 5")
    assert "@bindings" in ir
    ir = test(owner.replace("this.events.send(1);", "for (let i=1;i<2;i=i+1) { this.events.send(i); }"),
              "1 2 21 3 32 31 4 43 5", track=True)
    assert "@nx_rx_register" in ir
    plain = test("class App { run() { return 0.0; } }", "", track="static")
    assert "@nx_rx_" not in plain and "@rx." not in plain and "@nx_tasks" not in plain
    print("release" if release else "debug", cases, "reactive cases OK")


if __name__ == "__main__":
    verify_structure()
    for release in (False, True):
        with TemporaryDirectory() as tmp:
            run(Path(tmp), release)
