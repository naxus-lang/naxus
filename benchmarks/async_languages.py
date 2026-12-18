"""Compare checked async batches across single-thread executors."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
from contextlib import ExitStack
import socket
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from adapter import HERE, build, digest, native_links, script
from languages import call, commands, display, mise_tools, rid
from measure import number, require
from programs import filename, generate

SOURCES = HERE / "async-src"
LANGUAGES = ("naxus", "cpp", "rust", "go", "typescript", "csharp")
COOPERATIVE = ("immediate", "yield", "staggered", "mapped")
CASES = COOPERATIVE + ("timer", "file", "cancel", "socket")
BACKEND = {"cpp": "C++23 / clang++ -O2 -pthread / coroutine FIFO / I/O workers (max 4)",
           "naxus": "Task.all / Task.yield", "rust": "Tokio 1.54.1 current_thread / yield_now",
           "go": "WaitGroup / Gosched (GOMAXPROCS=1)", "typescript": "Promise.all / microtask (Node SEA)",
           "csharp": "WhenAll / Task.Yield (FIFO SynchronizationContext)"}


def workload(case, width):
    limits = {"socket":[1]*width, "timer":[1]*width, "file":[1]*width, "cancel":[1]*width,
              "immediate": [0]*width, "yield": [8]*width,
              "staggered": list(range(1, width+1)), "mapped": list(range(1, width+1))}[case]
    expected = []
    for n, limit in enumerate(limits, 1):
        v = n
        for i in range(limit):
            v = (v*33+i+17) & 2147483647
        expected.append(v)
    return dict(width=width, case=case, expected=expected, answer=sum(expected),
                yields=sum(limits), limit="n" if case in ("staggered", "mapped") else str(limits[0]))


def render(name, spec, rounds, warmup):
    names = [f"v{i}" for i in range(spec["width"])]
    mapped = name == "main.nx" and spec["case"] == "mapped"
    if mapped:
        names = [f"values[{i}]" for i in range(spec["width"])]
    values = spec["expected"]
    substitutions = dict(limit=spec["limit"], width=len(values), answer=sum(values),
                         rounds=rounds, warmup=warmup, expected=", ".join(map(str, values)),
                         names=", ".join(names), sum=" + ".join(names),
                         calls=", ".join(f"this.child({i+1})" for i in range(len(values))),
                         checks="\n    ".join(f"if ({n} != {v}) {{ return -1.0; }}"
                                             for n, v in zip(names, values)))
    text = (SOURCES / (name+".in")).read_text()
    if name == "main.nx":
        body = "    return n;\n" if not spec["yields"] else (SOURCES/"yield.nx.in").read_text()
        start = "let [@NAMES@] = await Task.all([@CALLS@]);"
        if mapped:
            start = """let inputs = new List<int>{};
    for (let i=1; i<=@WIDTH@; i=i+1) { inputs.add(i); }
    let values = await Task.all(inputs.map(n => this.child(n)));"""
        text = text.replace("@BODY@", body).replace("@START@", start)
    if name == "main.cpp":
        fds = spec.get("descriptors", range(3, 3 + 2 * spec["width"]))
        substitutions.update(case=spec["case"].upper(), ports=", ".join(map(str, fds)))
    elif spec["case"] not in COOPERATIVE and name!="host.c":
        text = event_case(name,text,spec)
    for key, value in substitutions.items():
        text = text.replace("@"+key.upper()+"@", str(value))
    return text


def runtime_scope(runtime, ir):
    # The driver replaces the generated CLI entry. Bracket the entire run,
    # including warmup and teardown, when the linked runtime supports it.
    header = runtime / "naxus_async.h"
    if ir.suffix == ".ll" and header.is_file() and "@nx_async_runtime_enter(" in ir.read_text():
        return ["-include", header]
    return []


def event_case(name, text, spec):
    case=spec["case"]
    # One suspension or one pre-cancelled operation, then the same checked hash.
    variants = {
        "main.nx": ("await Task.yield();", "await Task.sleep(1);",
                    'let text=await Task.readTextAsync("input.txt"); if(text.length()!=4096){return 0;}',
                    'let c=new AbortController(); c.abort(); if(c.signal.aborted==false){return 0;}'),
        "main.rs": ("task::yield_now().await;", "tokio::time::sleep(std::time::Duration::from_millis(1)).await;",
                    'assert_eq!(tokio::fs::read_to_string("input.txt").await.unwrap().len(),4096);',
                    'let t=task::spawn(std::future::pending::<()>()); t.abort(); assert!(t.await.unwrap_err().is_cancelled());'),
        "main.go": ("runtime.Gosched()", "time.Sleep(time.Millisecond)",
                    'data,err:=os.ReadFile("input.txt"); if err!=nil || len(data)!=4096 {panic("read")}',
                    'ctx,cancel:=context.WithCancel(context.Background());cancel();<-ctx.Done()'),
        "main.ts": ("await Promise.resolve();", "await new Promise<void>(resolve => setTimeout(resolve,1));",
                    'if((await require("node:fs/promises").readFile("input.txt","utf8")).length!==4096) throw Error("read");',
                    'const c=new AbortController(); c.abort(); if(!c.signal.aborted) throw Error("cancel");'),
        "main.cs": ("await Task.Yield();", "await Task.Delay(1);",
                    'if((await System.IO.File.ReadAllTextAsync("input.txt")).Length!=4096) throw new Exception();',
                    'using var c=new CancellationTokenSource();c.Cancel();if(!c.IsCancellationRequested) throw new Exception();'),
    }
    target,*bodies=variants[name]
    if case=="socket":
        fds=spec.get("descriptors",list(range(3,3+2*spec["width"])))
        ports=", ".join(map(str,fds))
        # Each child writes to one end, then reads the byte from its own peer.
        # Inherit pairs from the launcher to exclude socket setup and network variance.
        if name=="main.nx":
            choose="\n      ".join(f"if(n=={k+1}){{tx={tx};rx={rx};}}" for k,(tx,rx) in enumerate(zip(fds[::2],fds[1::2])))
            body="let tx=0;let rx=0;"+choose+"""
      await Task.writeSocketAsync(tx,"x");
      let byte=await Task.readSocketAsync(rx);
      if(byte!="x"){return 0;}"""
        elif name=="main.rs":
            body="""task::spawn_blocking(move || {
            use std::{io::{Read, Write},os::{fd::FromRawFd,unix::net::UnixStream},mem::ManuallyDrop};
            let fds=[PORTS];
            let i=(n as usize-1)*2;
            let mut tx=ManuallyDrop::new(unsafe{UnixStream::from_raw_fd(fds[i])});
            let mut rx=ManuallyDrop::new(unsafe{UnixStream::from_raw_fd(fds[i+1])});
            tx.write_all(b"x").unwrap();
            let mut v=[0];rx.read_exact(&mut v).unwrap();assert_eq!(v[0],120);
        }).await.unwrap();"""
        elif name=="main.go":
            text=text.replace('"time"', '"time"\n    "syscall"')
            body="""fds:=[...]int{PORTS}
        k:=(n-1)*2
        data:=[]byte{120}
        if m,e:=syscall.Write(fds[k],data); e!=nil || m!=1 {panic("send")}
        data[0]=0
        if m,e:=syscall.Read(fds[k+1],data); e!=nil || m!=1 || data[0]!=120 {panic("recv")}"""
        elif name=="main.ts":
            body="""const fds=[PORTS],k=(n-1)*2,fs=require("node:fs");
        const buf=new Uint8Array(1);
        await new Promise<void>((resolve,reject)=>fs.write(fds[k],"x",(e:Error,m:number)=>e||m!==1?reject(e):resolve()));
        await new Promise<void>((resolve,reject)=>fs.read(fds[k+1],buf,0,1,null,(e:Error,m:number)=>e||m!==1?reject(e):resolve()));
        if(buf[0]!==120) throw Error("recv");"""
        else:
            text='using System.Net.Sockets;\n'+text
            body="""int[] fds={PORTS};int k=(int)(n-1)*2;
            using var tx=new Socket(new SafeSocketHandle(new IntPtr(fds[k]),false));
            using var rx=new Socket(new SafeSocketHandle(new IntPtr(fds[k+1]),false));
            byte[] buf={120};
            if(await tx.SendAsync(buf.AsMemory(),SocketFlags.None)!=1) throw new Exception();
            buf[0]=0;
            if(await rx.ReceiveAsync(buf.AsMemory(),SocketFlags.None)!=1||buf[0]!=120) throw new Exception();"""
        text=text.replace(target,body.replace("PORTS",ports))
    else:
        text=text.replace(target,bodies[("timer","file","cancel").index(case)])
    if name=="main.rs" and case=="timer":
        text=text.replace(".build()",".enable_time().build()")
    if name=="main.go" and case in ("file","cancel"):
        text=text.replace('"time"', '"time"\n    "'+("os" if case=="file" else "context")+'"')
    if name=="main.ts" and case in ("socket","file"):
        text='declare function require(name:string):any;\n'+text
    if name=="main.cs":
        text=text.replace("readonly Queue<","readonly System.Collections.Concurrent.BlockingCollection<")
        text=text.replace("ready.Enqueue(","ready.Add(").replace("ready.Dequeue()","ready.Take()")
    return text


def prepare(folder, lang, spec, args, cc, compiler):
    folder.mkdir()
    repo = args.compiler
    renderer = render
    if args.reactive:
        from reactive import render as renderer
    generate(folder, lang, 1, 1, 0)
    name = filename(lang, 0)
    (folder/name).write_text(renderer(name, spec, args.rounds, args.warmup))
    exe = folder / "App"
    if lang == "go":
        (folder/"go.mod").write_text(f"module example.org/{folder.parent.name}\n\ngo 1.26\n")
    if lang == "rust" and not args.reactive:
        for f in ("Cargo.toml", "Cargo.lock"):
            shutil.copyfile(SOURCES/(f+".in"), folder/f)
        call(folder, "cargo", "fetch", "--locked")
        exe = folder/"target/release/App"
    if lang == "csharp":
        call(folder, "dotnet", "restore", "App.csproj", "-r", rid())
        exe = folder/"dist/App"
    if lang == "naxus":
        (folder/"host.c").write_text(renderer("host.c", spec, args.rounds, args.warmup))
    start = perf_counter_ns()
    if lang == "rust" and not args.reactive:
        call(folder, "cargo", "build", "--frozen", "--release", "--target-dir", "target")
    elif lang == "naxus":
        ir = folder/"app.ll"
        # Match measure.py. The restricted host ABI rejects List operations.
        call(folder, compiler, "compile", name, "-o", ir)
        text = ir.read_text()
        require(text.count("define i32 @main()") == 1, "unexpected entry ABI")
        ir.write_text(text.replace("define i32 @main()", "define internal i32 @unused_main()"))
        call(folder, cc, "-O2", "-Wno-override-module", ir, "host.c", *runtime_scope(repo/"runtime", ir),
             *native_links(repo, ir), "-o", exe)
    else:
        for cmd in commands(lang, folder, cc, compiler, repo, False):
            if lang == "cpp":
                cmd.append("-pthread")
            call(folder, *cmd)
    build_ms = (perf_counter_ns()-start)/1e6
    isolated = folder/"standalone"
    isolated.mkdir()
    if spec["case"]=="file":
        (isolated/"input.txt").write_bytes(b"a"*4096)
    app = isolated/"App"
    shutil.copy2(exe, app)
    if lang == "naxus" and spec["yields"] and spec["width"] > 1 and spec["case"]!="cancel":
        code = ir.read_text()
        require(".poll" in code, "missing Task dispatch")
        if spec["case"] == "mapped":
            require(".records = getelementptr" in code, "missing variable-length Task frames")
    return app, dict(build_ms=build_ms, bytes=app.stat().st_size, source_sha256=digest(folder/name),
                     binary_sha256=digest(app), samples=[])


def parse(stdout, answer):
    parts = stdout.split()
    require(len(parts) == 2 and parts[0] == str(answer) and parts[1].isdigit(),
            f"expected {answer} and elapsed ns, got {stdout[:120]}")
    return int(parts[1])/1e6


def execute(app, answer, rss=None, fds=()):
    start = perf_counter_ns()
    cmd=[rss,app] if rss else [app]
    p=subprocess.run(cmd,cwd=app.parent,pass_fds=fds,text=True,capture_output=True,timeout=1200)
    require(p.returncode==0,f"{cmd}: {p.returncode} {p.stderr[-1500:]}")
    total = (perf_counter_ns()-start)/1e6
    runtime = parse(p.stdout, answer)
    if rss:
        return number(p.stderr, "rss_bytes")
    return dict(runtime_ms=runtime, process_ms=total)


def markdown(data):
    rows = ["# 非同期処理の言語別測定", "", f"測定 ID {data['id']} / {data['system']} / {data['cpu']}",
            f"各プロセスで {data['warmup']} 回予熱後に {data['rounds']} 回反復。{data['runs']} 標本の中央値。", "",
            "| 処理 | 子の数 | 言語 | 反復全体 ms | 起動・予熱込み ms | RSS MiB | ビルド ms | 実行ファイル B |",
            "|---|---:|---|---:|---:|---:|---:|---:|"]
    for spec in data["cases"]:
        for lang, case in spec["languages"].items():
            def mid(key):
                return median(s[key] for s in case["samples"])
            runtime = mid("runtime_ms")
            elapsed = f"{runtime:.6f}" if runtime else "分解能未満"
            rows.append(f"| {spec['case']} | {spec['width']} | {display(lang)} | {elapsed} | "
                        f"{mid('process_ms'):.3f} | {mid('rss_bytes')/1048576:.2f} | "
                        f"{case['build_ms']:.2f} | {case['bytes']:,} |")
    if data.get("reactive"):
        rows[0] = "# 静的な同期イベント配信"
        rows[5] = rows[5].replace("子の数", "購読数")
        rows += ["", "各反復で256件を発行し、登録順を含む累積値を検算。direct は直接計算、fanout は Naxus の静的購読と他言語の静的コールバック。動的登録、Rx ライブラリや I/O は含まない。定数化やインライン展開の影響を含む。RSS は別プロセスで計測。", ""]
        rows += [f"- {display(k)} / {v}" for k, v in data["versions"].items()]
        return "\n".join(rows)+"\n"
    rows += ["", "## 実行条件", "", "各子の中断回数は immediate が 0、yield が 8、staggered と mapped が 1 から子の数まで。mapped は Naxus のみ入力 List の生成と可変長実行を含む。"
             "計算結果を子ごとに検査し、全反復の合計を照合した。timer は 1 ms、file は 4096 バイトのローカルファイル読取、socket は子ごとに事前接続した Unix socketpair で 1 バイト送受信、cancel は各言語の中止要求と状態確認。中止機構とタスク生成の費用は異なる。",
             "RSS は別プロセスで取得。ビルドは各条件で 1 回の参考値。復元を除き、Rust は Tokio のビルドも含む。"
             "各実装の最適化、タスク生成、JIT、ランタイム同梱の違いを含む。", ""]
    rows += [f"- {display(k)} / {BACKEND[k]} / {v}" for k, v in data["versions"].items()]
    return "\n".join(rows)+"\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=HERE.parent)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--languages", nargs="+", choices=LANGUAGES, default=LANGUAGES)
    reactive = "--reactive" in sys.argv
    parser.add_argument("--reactive", action="store_true")
    available, defaults, make = CASES, COOPERATIVE, workload
    if reactive:
        import reactive as suite
        available = defaults = suite.CASES
        make = suite.workload
    parser.add_argument("--cases", nargs="+", choices=available, default=defaults)
    parser.add_argument("--sizes", type=int, nargs="+", default=[2, 64])
    parser.add_argument("--runs", type=int, default=len(LANGUAGES))
    parser.add_argument("--rounds", type=int, default=1000)
    parser.add_argument("--warmup", type=int, default=100)
    parser.add_argument("--mise", action="store_true")
    args = parser.parse_args()
    if not (0 if reactive else 1) <= min(args.sizes) <= max(args.sizes) <= 256 or args.runs < 1 or args.rounds < 1 or args.warmup < 0:
        parser.error("sizes 1..256 (reactive 0..256), positive runs/rounds and nonnegative warmup required")
    if any(len(set(s)) != len(s) for s in (args.sizes, args.cases, args.languages)):
        parser.error("duplicate inputs")
    specs = [make(case, width) for width in args.sizes for case in args.cases]
    if args.warmup >= 2**31 or args.rounds >= 2**31 or any(s["answer"]*args.rounds >= 2**53 for s in specs):
        parser.error("counter or checksum exceeds the shared integer range")
    tools = mise_tools(args.languages)
    if args.mise and tools:
        flags = [arg for arg in sys.argv[1:] if arg != "--mise"]
        os.execvp("mise", ["mise", "exec", *tools, "--", "python3", "-B", __file__, *flags])
    args.compiler = args.compiler.resolve()
    out = (args.out or args.compiler/"out/perf").resolve()
    label = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    dest = out/("reactive-languages" if reactive else "async-languages")/label
    dest.mkdir(parents=True)
    os.environ.update(DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1",
                      DOTNET_GENERATE_ASPNET_CERTIFICATE="false", GOWORK="off")
    cc = script(args.compiler, "split_build").clang_path()
    data = dict(id=label, system=platform.platform(), cpu=platform.machine(), cases=[], versions={},
                runs=args.runs, rounds=args.rounds, warmup=args.warmup, backends=suite.BACKEND if reactive else BACKEND, reactive=reactive,
                harness={f.name:digest(f) for f in [*SOURCES.glob("*.in"), Path(__file__),
                         HERE/"languages.py", HERE/"rss.c", HERE/"App.csproj", HERE/"programs.py"]})
    if reactive:
        data["harness"]["reactive.py"] = digest(HERE/"reactive.py")
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        rss = root/"rss"
        call(root, cc, "-O2", HERE/"rss.c", "-o", rss)
        if sys.platform == "darwin":
            data["cpu"] = call(root, "sysctl", "-n", "machdep.cpu.brand_string").stdout.strip()
        compiler = None
        for lang in args.languages:
            if lang == "naxus":
                compiler, _, meta = build(args.compiler, root, out)
                data["compiler"] = meta
                version = meta["commit"][:12]+" / "+call(root, cc, "--version").stdout.splitlines()[0]
            elif lang == "cpp":
                version = call(root, Path(cc).with_name("clang++"), "--version").stdout.splitlines()[0]
            else:
                cmds = {"rust":[["rustc","--version"]], "go":[["go","version"]],
                        "typescript":[["tsc","--version"],["node","--version"]], "csharp":[["dotnet","--version"]]}
                version = " / ".join(call(root,*cmd).stdout.strip() for cmd in cmds[lang])
            data["versions"][lang] = version
        for spec in specs:
            print(spec["case"], spec["width"], flush=True)
            cases = spec["languages"] = {}
            answer = spec["answer"]*args.rounds
            with TemporaryDirectory(dir=root) as scratch, ExitStack() as stack:
                fds=[]
                if spec["case"]=="socket":
                    for _ in range(spec["width"]):
                        fds.extend(stack.enter_context(s).fileno() for s in socket.socketpair())
                    spec["descriptors"]=fds
                apps = {}
                for lang in args.languages:
                    apps[lang], cases[lang] = prepare(Path(scratch)/lang, lang, spec, args, cc, compiler)
                    execute(apps[lang], answer, fds=fds)
                for i in range(args.runs):
                    offset = i % len(args.languages)
                    order = args.languages[offset:] + args.languages[:offset]
                    for lang in order:
                        cases[lang]["samples"].append(execute(apps[lang], answer, fds=fds))
                    for lang in order:
                        cases[lang]["samples"][-1]["rss_bytes"] = execute(apps[lang], answer, rss, fds)
            data["cases"].append(spec)
            (dest/"report.json").write_text(json.dumps(data, indent=2)+"\n")
            (dest/"report.md").write_text(markdown(data))
    print(dest/"report.md")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
