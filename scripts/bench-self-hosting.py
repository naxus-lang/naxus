"""Run the same AOT parser with allocation and token storage variants."""
from pathlib import Path
from shutil import copytree
from statistics import median
from subprocess import run, check_output
from tempfile import TemporaryDirectory
from split_build import clang_path
import sys

source = Path("examples/compiler-mini/self/src")
Path("out").mkdir(exist_ok=True)
with TemporaryDirectory(dir="out") as tmp:
    root = Path(tmp).resolve()
    copytree(source, root, dirs_exist_ok=True)
    (root/"clock-ffi.nx").write_text("extern function nx_bench_start(): void;\nextern function nx_bench_int(n: int): void;\n")
    lexer = (source/"lexer.nx").read_text()
    token = (source/"token.nx").read_text()
    main = (source/"main.nx").read_text()
    main = "import { nx_bench_start, nx_bench_int } from './clock-ffi.nx';\n" + main[:main.index("  showTokenKind")] + """
  @UseInterceptor(Errors)
  run() {
    let source = this.files.readText("input.nx");
    let total = 0;
    nx_bench_start();
    for (let i = 0; i < 100; i = i + 1) {
      let tokens = this.lexer.tokenize(source);
      let nodes = this.parser.parse(tokens);
      total = total + nodes.length() + tokens.length();
    }
    nx_bench_int(total);
    return 0.0;
  }
}
"""
    (root/"main.nx").write_text(main)
    clock = root/"clock.c"
    clock.write_text('#include <sys/resource.h>\n' + Path("scripts/runtime-clock.c").read_text().replace(
        "int64_t elapsed = now_ns() - start;", """int64_t elapsed = now_ns() - start;
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage)) abort();
    printf("%ld ", usage.ru_maxrss);"""))
    programs = {}
    if "--before" in sys.argv:
        # Compare a previous executable with its matching C storage implementation.
        before, old_list = sys.argv[sys.argv.index("--before")+1:]
        ir = root/"before.ll"
        run([before, "compile", root/"main.nx", "-o", ir], check=True)
        programs["before"] = root/"before"
        run([clang_path(), "-O2", "-Wno-override-module", ir, clock, old_list,
             *[f"runtime/naxus_{n}.c" for n in ("rt","io","json","map")],
             *(["-liconv"] if sys.platform == "darwin" else []), "-o", programs["before"]], check=True)
    session = root/"parse-session.nx"
    original = session.read_text()
    for mode in ("range", "reference", "mixed", "text"):
        session.write_text(original)
        if mode == "reference":
            borrowed = original.replace("if (tokens[at].kind != kind)", "let token = &tokens[at];\n    if (token.kind != kind)").replace("offset: tokens[at].start", "offset: token.start", 1)
            assert borrowed != original
            session.write_text(borrowed)
        if mode in ("mixed", "text"):
            (root/"token.nx").write_text(token.replace("end: int;", "end: int; text: string;"))
            extra = "let text = source.substring(start, i);"
            if mode == "mixed":
                extra = """let text = "";
        if (kind == TokenKind.Identifier) { text = source.substring(start, i); }
        if (kind == TokenKind.Integer) { text = source.substring(start, i); }
        if (kind == TokenKind.StringLiteral) { text = source.substring(start, i); }"""
            (root/"lexer.nx").write_text(lexer.replace("tokens.add(new Token { kind: kind", extra + "\n        tokens.add(new Token { kind: kind")
                                         .replace("end: i }", "end: i, text: text }").replace("end: size }",'end: size, text: "" }'))
        ir = root/"app.ll"
        run(["target/release/naxus", "compile", root/"main.nx", "-o", ir], check=True)
        for boxed in ([False, True] if mode == "range" else [False]):
            label = mode + ("-boxed" if boxed else "")
            programs[label] = root/label
            run([clang_path(), "-O2", "-Wno-override-module", *(["-DNAXUS_BOXED_ROWS"] if boxed else []),
                 ir, clock, *[f"runtime/naxus_{n}.c" for n in ("rt","io","json","map","list")],
                 *(["-liconv"] if sys.platform == "darwin" else []), "-o", programs[label]], check=True)
    for label, body in [("short", (source.parent/"input.nx").read_text()),
                        ("long", "class X {f(){let " + "x"*4096 + "=1;}}"),
                        ("deep", "class X {f(){return " + "("*64+"1"+")"*64+";}}"),
                        ("many", "class X {"+ "".join(f"f{i}(a:int){{let y = a * 2 + 3;return y;}}" for i in range(100)) + "}")]:
        (root/"input.nx").write_text(body)
        times = {key: [] for key in programs}
        memory = {key: [] for key in programs}
        totals = set()
        rust = []
        for i in range(8):
            rust.append(int(check_output([Path("target/release/examples/syntax-dump").resolve(), "--bench"],cwd=root))/1e6)
            keys = list(programs)
            shift = i % len(keys)
            for key in keys[shift:]+keys[:shift]:
                rss, ns, count = map(int, check_output([programs[key]],cwd=root).split())
                totals.add(count)
                if i:
                    times[key].append(ns/1e6)
                    memory[key].append(rss if sys.platform == "darwin" else rss*1024)
        assert len(totals)==1 and min(totals)>0
        print(label, "rust", round(median(rust[1:]),3),"ms/100")
        for key, values in times.items():
            print(label,key,round(median(values),3),"ms/100",median(memory[key]) if memory[key] else "-", "peak RSS bytes",flush=True)
