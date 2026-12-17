"""End-to-end regressions for event dispatch and the embedded clock."""
from pathlib import Path
from subprocess import run, Popen, TimeoutExpired
from tempfile import TemporaryDirectory
import os
import platform
import socket
import time
import re

from split_build import ROOT, Builder, clang_path, runtime_links
from standalone import BOARD

compiler = ROOT / "target/debug/naxus"


def compile_case(source, *options, reject=None):
    main.write_text(source)
    result = run([compiler, "compile", main, *options, "-o", ir], capture_output=True, text=True)
    if reject:
        assert result.returncode and reject in result.stderr, result
        return
    assert not result.returncode, result.stderr
    run(["llvm-as", ir, "-o", os.devnull], check=True)


def link(flags):
    run([clang_path(), "-Wno-override-module", *flags, ir, *runtime_links([ir]), "-o", exe], check=True)


def check(name, source, stdout="", error="", track=False):
    compile_case(source)
    flags = []
    if track:
        ir.write_text(re.sub(r"@(malloc|calloc|aligned_alloc|realloc|free)\(", r"@tracked_\1(", ir.read_text()))
        flags = ["-DNX_ALLOC_PROFILE", "-include", ROOT/"scripts/track-alloc.h", ROOT/"scripts/track-alloc.c"]
    for opt in ("-O0", "-O2", "-O1"):
        link([opt, *flags, *(["-fsanitize=address,undefined"] if opt == "-O1" else [])])
        def execute(at):
            p = run([exe], timeout=6, cwd=d, capture_output=True, text=True,
                    env={**os.environ, "NX_FAIL_AT":str(at)})
            assert p.returncode >= 0 and "Sanitizer" not in p.stderr and "runtime error:" not in p.stderr, p
            if track:
                assert "remaining=0 live=0" in p.stderr, p
            return p
        p = execute(0)
        assert (p.returncode, p.stdout.split()) == (int(bool(error)), stdout.split()) and error in p.stderr, (name,p)
        if track and opt=="-O1":
            for i in range(1, int(re.search(r"allocations=(\d+)", p.stderr)[1])+1):
                attempt=execute(i)
                if attempt.returncode == 0:
                    # allSettled catches allocation failures after the race.
                    result = attempt.stdout.split()
                    assert name.startswith("owned ") and result[0]==stdout.split()[0], (name,i,attempt)
                    assert len(result)==3 and ({"5", "-5"} & set(result[1:])), (name,i,attempt)
    print(name, "passed", flush=True)


def app(body):
    return "class App { async run() { " + body + " return 0.0; } }"


with TemporaryDirectory(dir=ROOT/"target") as tmp:
    d = Path(tmp)
    main, ir, exe = d/"main.nx", d/"app.ll", d/"app"
    run([clang_path(),"-O2",ROOT/"scripts/test-reactor.c",ROOT/"runtime/naxus_core.c",
         "-lm","-pthread","-o",exe],check=True)
    run([exe],check=True,timeout=10,cwd=d)
    clock = ROOT/"examples/async-clock"
    source = (clock/"main.nx").read_text()
    compile_case(source, "--entry", "baremetal", reject="禁止")
    compile_case(source, "--entry", "baremetal", "--async-driver", "clock")
    for driver in ("clock.c", "counter.c"):
        for opt in ("-O0", "-O2"):
            run(["clang", "--target=aarch64-none-elf", "-mstrict-align", opt, "-nostdlib",
                 "-Wl,-T,"+str(BOARD/"virt.ld"), BOARD/"start.S", ir, clock/driver, "-o", exe], check=True)
            try:
                run(["qemu-system-aarch64", "-M", "virt", "-cpu", "cortex-a53", "-nographic",
                     "-monitor", "none", "-kernel", exe], capture_output=True, timeout=2, check=True)
            except TimeoutExpired as e:
                assert e.stdout == b"!", e.stdout
            else:
                raise AssertionError("expected wfe")
        print("QEMU",driver,"passed", flush=True)
    if platform.machine().lower() in ("arm64","aarch64"):
        (d/"host.c").write_text("""
        extern int naxus_run(double *);
        #include <stdint.h>
        extern int64_t nx_clock_ms(void);
        int main(void) {
            double out;
            long long start = nx_clock_ms();
            return naxus_run(&out) || out != 42 || nx_clock_ms() - start < 40;
        }
        """)
        run([clang_path(),"-O2","-Wno-override-module",ir,clock/"host.c",d/"host.c","-o",exe],check=True)
        run([exe],timeout=4,check=True)
        print("native AArch64 hosted clock passed",flush=True)
    compile_case(app("await Task.yield();"))
    assert "nx_async_" not in ir.read_text()
    for name in ("NoHeap","NoOs","NoRuntime"):
        path = {"NoHeap":"no-heap","NoOs":"no-os","NoRuntime":"no-runtime"}[name]
        compile_case(f"import {{ {name} }} from 'stdlib/effects/{path}.nx';"+
                     app("await Task.sleep(1);").replace("async run",f"@{name}() async run"),reject=name)
    compile_case(app('await Task.writeTextAsync("input","a");'),"--entry","baremetal","--async-driver","clock",reject="時計ドライバ")
    compile_case("""class App {
      async unused(): Future<string>{return await Task.readTextAsync("unreachable");}
      async run(){await Task.sleep(1);return 0.0;}
    }""")
    assert "nx_async_runtime" not in ir.read_text()
    flags = runtime_links([ir])
    assert "-DNX_ASYNC_FILES=0" in flags and "-DNX_ASYNC_SOCKETS=0" in flags
    compile_case(app('let s=await Task.readTextAsync("input");'))
    flags = runtime_links([ir])
    assert "-DNX_ASYNC_FILES=0" not in flags and "-DNX_ASYNC_LINES=0" in flags
    assert ir.read_text().count("call void @nx_async_runtime_enter()") == 1
    assert ir.read_text().count("call void @nx_async_runtime_leave()") == 1
    compile_case(app('let s=await Task.readTextAsync("host-input");'), "--entry", "host")
    (d/"host.c").write_text("""
#include "naxus_async.c"
#include <assert.h>
extern int naxus_run(double *);
int main(void) {
    double result;
    assert(naxus_run(NULL) == -1 && !loop.runtime_depth);
    assert(naxus_run(&result) != 0 && !loop.started && !loop.runtime_depth);
    FILE *input = fopen("host-input", "w");
    assert(input && !fclose(input));
    nx_async_runtime_enter();
    for (int i = 0; i < 50; i++) {
        assert(!naxus_run(&result) && result == 0);
        assert(loop.started == 1 && !loop.list && loop.runtime_depth == 1);
    }
    nx_async_runtime_leave();
    assert(!loop.started && !loop.runtime_depth);
    assert(!naxus_run(&result) && !loop.started && !loop.runtime_depth);
}
""")
    deps = [p for p in runtime_links([ir]) if p != ROOT/"runtime/naxus_async.c"]
    run([clang_path(),"-O2","-Wno-override-module","-I",ROOT/"runtime",ir,d/"host.c",
         *deps,"-o",exe],check=True)
    run([exe],check=True,cwd=d,timeout=6)
    print("worker reuse and host cleanup passed",flush=True)
    check("timer and race", (ROOT/"examples/async-events/main.nx").read_text(), "1 1 5 0 1 2")
    check("timeout", app("await Task.sleep(1000).timeout(2);"),error="TimeoutError",track=True)
    check("cancel before launch",app("let t=Task.spawn(Task.sleep(999));t.cancel();await t;"),error="AbortError")
    check("cancel waiting",app("let t=Task.spawn(Task.sleep(999));await Task.yield();t.cancel();t.cancel();await t;"),error="AbortError")
    check("late abort after completion",app("let c=new AbortController();await Task.sleep(1,c.signal);c.abort();c.abort();if(c.signal.aborted){console.log(1);}"),"1")
    compile_case(app("let c=new AbortController();let signal=c.signal;signal.abort();"),reject="読み取り専用")
    check("deferred timeout",app("let job=Task.sleep(500).timeout(1);await job;"),error="TimeoutError")
    check("signal", """class App {
      async work(signal:AbortSignal):Future<int>{signal.throwIfAborted();await Task.sleep(999,signal);return 1;}
      async run(){let c=new AbortController();let t=Task.spawn(this.work(c.signal));await Task.sleep(2);
        c.abort();c.abort();let r=await t;return double(r);}
    }""",error="AbortError")
    check("dynamic delays","""class App {
      async work(n:int):Future<int>{await Task.sleep(n);return n+1;}
      async run(){let xs=new List<int>{};xs.add(10);xs.add(1);let r=await Task.all(xs.map(n=>this.work(n)));
        console.log(r[0]);console.log(r[1]);return 0.0;}
    }""","11 2",track=True)
    settled = """class App {
      async work(n:int):Future<int>{await Task.sleep(n);return n;}
      async run(){let [a,b]=await Task.allSettled([this.work(1),this.work(-1)]);
        if(a.ok){console.log(a.value);}if(b.ok){console.log(b.value);}else{console.log(b.error);}return 0.0;}
    }"""
    (d/"failure.nx").write_text("struct Failure { value: int; }")
    check("mixed outcomes", """import { Failure } from './failure.nx';
    class App {
      async work(n:int):Future<int>{await Task.sleep(1);if(n==1){throw new Failure{value:n};}return n;}
      async cancelled():Future<int>{let controller=new AbortController();controller.abort();await Task.sleep(100,controller.signal);return 0;}
      async run(){let {ok,failed,aborted}=await Task.allSettled({ok:this.work(42),failed:this.work(1),aborted:this.cancelled()});
        if(ok.ok){console.log(ok.value);}if(failed.ok){console.log(0);}else{console.log(1);}
        if(aborted.ok){console.log(0);}else{console.log(aborted.error);}return 0.0;}
    }""","42 1 -12")
    check("settled",settled,"1 -13")
    compile_case(settled.replace("if(a.ok){console.log(a.value);}","console.log(a.value);"),reject="判別")
    (d/"row.nx").write_text("struct Row { value: string; }")
    check("struct results", """import { Row } from './row.nx';
class App {
 async work(n:int):Future<Row>{await Task.sleep(n);return new Row{value:"ab"+"c"};}
 async run(){
 let w=await Task.race([this.work(1),this.work(10)]);console.log(w.value);
 let {a,b}=await Task.allSettled({a:this.work(0),b:this.work(-1)});
 if(a.ok){console.log(a.value.value);}if(b.ok){console.log(b.value.value);}else{console.log(b.error);}
 return 0.0;}}
""","abc abc -13")
    compile_case("""class App{
        async a():Future<string>{await Task.yield();return "ok";}
        async b():Future<int>{await Task.yield();return 1;}
        async run(){let x=await Task.race([this.a(),this.b()]);return 0.0;}}
        """,reject="結果型")
    compile_case(app("""let fs=new List<()=>int>{};let xs=new List<int>{};
        fs.add(()=>xs.length());for(let f of fs){console.log(f());}"""),reject="捕捉")
    check("owned string", """class App{
async name(n:int):Future<string>{await Task.sleep(n);return "a"+"b";}
async run(){
let win=await Task.race([this.name(1),this.name(4)]);console.log(win);
let [a,b]=await Task.allSettled([this.name(1),this.name(3)]);if(a.ok){console.log(a.value);}else{console.log(a.error);}if(b.ok){console.log(b.value);}else{console.log(b.error);}return 0.0;}}
""","ab ab ab",track=True)
    check("owned list", """class App{
async name(n:int):Future<List<int>>{await Task.sleep(n);let xs=new List<int>{};xs.add(n);return xs;}
async run(){
let win=await Task.race([this.name(1),this.name(4)]);console.log(win[0]);
let [a,b]=await Task.allSettled([this.name(1),this.name(3)]);if(a.ok){console.log(a.value[0]);}else{console.log(a.error);}if(b.ok){console.log(b.value[0]);}else{console.log(b.error);}return 0.0;}}
""","1 1 3",track=True)
    check("registered functions", """class App{
make(n:int):List<(x:int)=>int>{
let fs=new List<(x:int)=>int>{};
for(let i=0;i<n;i=i+1){if(i>0){fs.add(x=>x+i);}fs.add(x=>x*n);}
return fs;}
use(fs:List<(x:int)=>int>):int{for(let f of fs){console.log(f(10));}return 1;}run(){let fs=this.make(3);console.log(this.use(fs));return 0.0;}}
""","30 11 30 12 30 1",track=True)
    check("capture string", app("""let fs=new List<()=>string>{};
    for(let i=0;i<2;i=i+1){let s="a"+"b";fs.add(()=>s);}
    for(let f of fs){console.log(f());}"""),"ab ab",track=True)
    check("lexical collection", app("""let x=4;let fs=[(a:int)=>a+x,(a:int)=>a*x];
      for(let f of fs){console.log(f(3));}"""),"7 12")
    check("function List", """class App { run(){let offset=4;
let fs=new List<(x:int)=>int>{};
fs.add((x:int)=>x+offset);
fs.add((n:int)=>n*offset);
for(let f of fs){console.log(f(2));}
return 0.0;}}
""","6 8")
    (d/"fallback.nx").write_text("""import { Interceptor } from 'stdlib/di/interceptor';
@Interceptor()
class Fallback {
  error(e: Error): string { return "fallback"; }
}
""")
    (d/"input").write_text("alpha\nbeta")
    check("DI and recovery", """import { AsyncFiles } from 'stdlib/io/async-files';
import { UseInterceptor } from 'stdlib/di/use-interceptor';
import { Fallback } from './fallback.nx';

class App {
  constructor(private files: AsyncFiles, private fallback: Fallback) {}

  @UseInterceptor(Fallback)
  async load(): Future<string> {
    return await this.files.readTextAsync("not-here.txt");
  }

  async run() {
    let text = await this.load();
    console.log(text);
    for await (let line of this.files.readLinesAsync("input")) {
      console.log(line);
    }
    return 0.0;
  }
}
""","fallback alpha beta")
    check("file",app('await Task.writeTextAsync("abc","hello");let s=await Task.readTextAsync("abc");console.log(s);'),"hello",track=True)
    check("missing file",app('let s=await Task.readTextAsync("missing");'),error="AsyncIoError")
    (d/"input").write_bytes("one\r\n二\nlast".encode())
    (d/"empty").write_bytes(b"")
    # Split a UTF-8 scalar across a refill, then span several blocks in one line.
    (d/"boundary").write_bytes(b"x"*8191+"二".encode()+b"\r\n\n"+b"y"*65537+b"\nz")
    check("line boundaries",app("""
        for await(let line of Task.readLinesAsync("boundary")){console.log(line.length());}
        """),"8192 0 65537 1",track=True)
    (d/"bad").write_bytes(b"ok\n"+b"a"*31+b"\xff")
    check("defer invalid line",app("""
        for await(let line of Task.readLinesAsync("bad")){console.log(line);break;}
        """),"ok")
    check("invalid buffered line",app("""
        for await(let line of Task.readLinesAsync("bad")){console.log(line);}
        """),"ok",error="AsyncIoError")
    (d/"chunk").write_bytes(b"a"*4096)
    check("owned file buffer",app("""
        let data=await Task.readTextAsync("chunk");
        console.log(data.length());
        """),"4096",track=True)
    check("backpressure",app('''let lines=Task.readLinesAsync("input");
      for await(let line of lines){await Task.sleep(1);console.log(line);}
      for await(let line of Task.readLinesAsync("empty")){console.log(42);}'''),"one 二 last")
    check("break", """class App {
      async *nums(): AsyncStream<int> {for(let i=0;i<4;i=i+1){await Task.yield();yield i;}}
      async run(){for await(let n of this.nums()){if(n==2){break;}console.log(n);}
      for await(let line of Task.readLinesAsync("input")){console.log(line);break;}
      return 0.0;}
    }""","0 1 one")
    check("early exit",app('for await(let line of Task.readLinesAsync("input")){console.log(line);return 0.0;}'),"one")
    left,right=socket.socketpair()
    with left,right:
        fd=left.fileno()
        right.settimeout(5)
        compile_case(app(f'let s=await Task.readSocketAsync({fd});await Task.writeSocketAsync({fd},s);'))
        link(["-O2"])
        with Popen([exe],pass_fds=(fd,)) as p:
            time.sleep(.025)
            right.sendall(b"ping")
            assert right.recv(4)==b"ping"
            assert p.wait(timeout=4)==0
        right.shutdown(socket.SHUT_WR)
        assert run([exe],pass_fds=(fd,),timeout=4).returncode==0
    # Force partial transfers through a small socket send buffer.
    left,right=socket.socketpair()
    with left,right:
        left.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,4096)
        fd=left.fileno()
        right.settimeout(5)
        payload=b"x"*262144
        (d/"large").write_bytes(payload)
        compile_case(app(f'let data=await Task.readTextAsync("large"); await Task.writeSocketAsync({fd},data);'))
        link(["-O2"])
        with Popen([exe],pass_fds=(fd,),cwd=d) as p:
            data=bytearray()
            while len(data)<len(payload):
                chunk=right.recv(8192)
                assert chunk
                data.extend(chunk)
            assert data==payload and p.wait(timeout=4)==0
        right.close()
        p=run([exe],pass_fds=(fd,),timeout=4,cwd=d,capture_output=True)
        assert p.returncode==1 and b"AsyncIoError" in p.stderr,p
    tcp = """class App{
async run(){
let server=await Task.listenAsync("127.0.0.1",0);
let port=Task.socketPort(server);
let [a,b]=await Task.all([Task.connectAsync("localhost",port),Task.acceptAsync(server)]);
let bytes=new List<int>{};bytes.add(0);bytes.add(255);
await Task.writeBytesAsync(a,bytes);
let data=await Task.readBytesAsync(b);console.log(data[0],data[1]);
await Task.writeSocketAsync(b,"hello");let msg=await Task.readSocketAsync(a);console.log(msg);
Task.closeSocket(a);Task.closeSocket(b);Task.closeSocket(server);
return 0.0;}}
"""
    check("TCP binary and text",tcp,"0 255 hello")
    check("accept timeout",app("""
        let server=await Task.listenAsync("127.0.0.1",0);
        let peer=await Task.acceptAsync(server).timeout(1);
    """),error="TimeoutError")
    check("invalid byte",tcp.replace("add(255)","add(256)"),error="AsyncIoError")
    check("closed handle",tcp.replace("Task.closeSocket(a);","Task.closeSocket(a);Task.closeSocket(a);"),
          "0 255 hello",error="AsyncIoError")
    compile_case(app('let s=await Task.listenAsync("127.0.0.1",0);'),"--entry","baremetal","--async-driver","clock",reject="時計ドライバ")
    tls = tcp.replace("connectAsync","connectTlsAsync").replace("acceptAsync(server)",
        'acceptTlsAsync(server,"cert.pem","key.pem")')
    run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
         "-keyout","key.pem","-out","cert.pem","-subj","/CN=localhost",
         "-addext","subjectAltName=DNS:localhost"],cwd=d,check=True,capture_output=True)
    check("untrusted TLS",tls,error="AsyncIoError")
    old = os.environ.get("SSL_CERT_FILE")
    os.environ["SSL_CERT_FILE"]=str(d/"cert.pem")
    try:
        check("TLS hostname mismatch",tls.replace('"localhost"','"127.0.0.1"'),error="AsyncIoError")
        check("TLS EOF",tls.replace("Task.closeSocket(b);",
              "let end=await Task.readBytesAsync(b);console.log(end.length());Task.closeSocket(b);"),
              "0 255 hello 0")
        check("TLS binary and text",tls,"0 255 hello")
    finally:
        if old is None:
            del os.environ["SSL_CERT_FILE"]
        else:
            os.environ["SSL_CERT_FILE"]=old
    print("socket wake and EOF passed")
    builder = Builder(compiler,d/"cache")
    for thin in (False,True):
        builder.build(clock/"main.nx",d/"split",None,direct=True,thinlto=thin,opt="-O2")
        assert run([d/"split"],timeout=4).returncode==42
        main.write_text(app('await Task.writeTextAsync("split-file","ok");'))
        builder.build(main,d/"split-file-app",None,direct=True,thinlto=thin,opt="-O2")
        run([d/"split-file-app"],cwd=d,timeout=4,check=True)
        assert (d/"split-file").read_text()=="ok"
        (d/"split-file").unlink()
    print("split builds passed")
