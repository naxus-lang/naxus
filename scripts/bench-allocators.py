"""Compare List storage policies on identical inputs. Instrument only separate runs."""
from pathlib import Path
from shutil import copytree, copyfile
from statistics import median
from subprocess import run, check_output
from tempfile import TemporaryDirectory
from split_build import clang_path
import sys
from time import perf_counter_ns

baseline = sys.argv[sys.argv.index("--baseline")+1] if "--baseline" in sys.argv else None

source = Path("examples/compiler-mini/self/src")
Path("out").mkdir(exist_ok=True)
with TemporaryDirectory(dir="out") as tmp:
    root = Path(tmp).resolve()
    copytree(source, root, dirs_exist_ok=True)
    copyfile("examples/cqrs-strict/article.nx", root/"article.nx")
    (root/"clock-ffi.nx").write_text("extern function nx_bench_start(): void;\nextern function nx_bench_int(n: int): void;\n")
    clock = root/"clock.c"
    clock.write_text('#include <sys/resource.h>\n' + Path("scripts/runtime-clock.c").read_text().replace(
        "int64_t elapsed = now_ns() - start;", """int64_t elapsed = now_ns() - start;
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage)) abort();
    printf("%ld ", usage.ru_maxrss);"""))
    lexer = root/"lexer.nx"
    lexer.write_text(lexer.read_text().replace("tokenize(source: string): List<Token> {\n    let tokens = new List<Token> {};",
        "tokenizeInto(source: string, tokens: List<Token>): void {").replace("    return tokens;", ""))
    parser = root/"parser.nx"
    parser.write_text(parser.read_text().replace("parse(tokens: List<Token>): List<Node>", "parseInto(tokens: List<Token>, nodes: List<Node>): void")
        .replace("    let nodes = new List<Node> {};", "").replace("    return nodes;", ""))
    (root/"input.nx").write_text("class X {" + "".join(f"f{i}(a:int){{let y = a * 2 + 3;return y;}}" for i in range(100)) + "}")
    imports = "import { nx_bench_start, nx_bench_int } from './clock-ffi.nx';\n"
    self_app = (source/"main.nx").read_text().split("  showTokenKind")[0]
    self_app = "import { Node } from './node.nx';\nimport { Token } from './token.nx';\n"+self_app
    runtime = [f"runtime/naxus_{n}.c" for n in ("rt","list","map","memory","io","json")]
    main, ir = root/"main.nx", root/"app.ll"

    def build(mode):
        exe = root/mode
        programs[mode]=exe
        flags=[clang_path(),"-Wno-override-module","-O2",ir,clock,*runtime,*(["-liconv"] if sys.platform=="darwin" else [])]
        run([*flags,"-o",exe],check=True)
        text=ir.read_text()
        for fn in ("malloc","free","aligned_alloc"):
            text=text.replace("@"+fn+"(", "@tracked_"+fn+"(")
        ir.write_text(text)
        run([*flags,"-include","scripts/track-alloc.h","-DNX_ALLOC_PROFILE","scripts/track-alloc.c","-o",root/"profile"],check=True)
        p=run([root/"profile"],cwd=root,text=True,capture_output=True,check=True)
        assert p.stderr.endswith("remaining=0 live=0\n"),p
        measurements[mode]=p.stderr.strip()

    def measure(name):
        times={m:[] for m in programs}
        rss={m:[] for m in programs}
        totals=set()
        for i in range(22 if baseline else 8):
            keys=list(programs)
            off=i%len(keys)
            for m in keys[off:]+keys[:off]:
                mem,ns,total=map(int,check_output([programs[m]],cwd=root).split())
                totals.add(total)
                if i >= (2 if baseline else 1):
                    times[m].append(ns/1e6)
                    rss[m].append(mem if sys.platform=="darwin" else mem*1024)
        assert len(totals)==1 and min(totals)>0
        if name=="entity":
            assert totals=={5000050000}
        for m in programs:
            print(name,m,round(median(times[m]),3),"ms",median(rss[m]),"RSS",measurements[m],flush=True)

    def compare(name):
        compilers = {"before":baseline,"after":"target/release/naxus"}
        samples = {m:[] for m in compilers}
        files = {}
        for i in range(22):
            keys=list(compilers)
            for m in (keys if i%2==0 else keys[::-1]):
                if name=="extern":
                    abi=' "C"' if m=="after" else ''
                    (root/"step-ffi.nx").write_text(f"extern{abi} function step(n:int):int;")
                start=perf_counter_ns()
                run([compilers[m],"compile",main,"-o",ir],check=True,capture_output=True)
                if i>=2:
                    samples[m].append((perf_counter_ns()-start)/1e6)
                files[m]=ir.read_bytes()
        print(name, "compile ms", {m: round(median(v),3) for m,v in samples.items()},
              "identical IR",files["before"]==files["after"], flush=True)
        for m in compilers:
            ir.write_bytes(files[m])
            build(m)
        measure(name)

    for name, header, init, loops, lists, body in [
        ("self", self_app, 'let source = this.files.readText("input.nx");', 100,
         [("tokens","Token",2048),("nodes","Node",2048)],
         "this.lexer.tokenizeInto(source,tokens); this.parser.parseInto(tokens,nodes); total = total + nodes.length() + tokens.length();"),
        ("list", "class App {", "", 100, [("xs","int",10000)],
         """for(let i=0;i<10000;i=i+1){xs.add(i);}
         for(let i=0;i<10000;i=i+1){xs[i]=xs[i]+1;} total=total+xs[9999];"""),
        ("article", "import { Article } from './article.nx';\nclass App {", "", 50,
         [("rows","Article",1000)], """for(let i=0;i<1000;i=i+1){
             rows.add(new Article { id:i,slug:"post",title:"Title",description:"short",body:"body",createdAt:"2026",updatedAt:"2026",version:1 });
             let item=&mut rows[i]; item.version=2; total=total+item.version;
         }""")]:
        programs, measurements = {}, {}
        for mode in ("standard","reserved","arena","arena-reserved","frame-reserved"):
            region = mode.startswith(("arena","frame"))
            make = "".join(f"let {key} = " + (f"a.list<{ty}>();" if region else f"new List<{ty}> {{}};") +
                           (f"{key}.reserve({cap});" if "reserved" in mode else "") for key,ty,cap in lists)
            work = make + body
            if region:
                work = ("parent.withFrame" if mode.startswith("frame") else "Arena.with")+"(a => {"+work+"});"
            loop=f"for(let r=0;r<{loops};r=r+1){{"+work+"}"
            if mode.startswith("frame"):
                loop="Arena.with(parent => {"+loop+"});"
            main.write_text(imports+header+"run(){"+init+"let total=0; nx_bench_start();"+
                loop+" nx_bench_int(total); return 0.0; }}")
            if baseline:
                compare(name)
                break
            run(["target/release/naxus","compile",main,"-o",ir],check=True)
            build(mode)
        if not baseline:
            measure(name)

    if baseline:
        programs, measurements = {}, {}
        with clock.open("a") as f:
            f.write("\nint64_t step(int64_t i) {return i+1;}\n")
        main.write_text(imports+"""import { step } from './step-ffi.nx';
class App { run(){let total=0; nx_bench_start();
for(let i=0;i<10000000;i=i+1){total=step(total);}
nx_bench_int(total); return 0.0;} }""")
        compare("extern")
        sys.exit(0)

    # Same number of insert/get/remove operations. The pool has one active
    # entity at a time. List.pop and Pool.get both produce independent copies.
    (root/"entity.nx").write_text("struct Entity { x:int; y:int; }")
    programs = {}
    for name, work in [
        ("list", """let rows = new List<Entity> {};
            for (let i=0; i<100000; i=i+1) {
              rows.add(new Entity {x:i, y:1});
              let item=rows.pop();
              total=total+item.x+item.y;
            }"""),
        ("pool", """Pool.with<Entity>(1, p => {
            for (let i=0; i<100000; i=i+1) {
              let id=p.insert(new Entity {x:i, y:1});
              let item=p.get(id);
              p.remove(id);
              total=total+item.x+item.y;
            }
          });""")]:
        main.write_text(imports+"import { Entity } from './entity.nx';\nclass App { run() { let total=0; nx_bench_start();"+work+
                        "nx_bench_int(total); return 0.0; }}")
        run(["target/release/naxus","compile",main,"-o",ir],check=True)
        build(name)
    measure("entity")
