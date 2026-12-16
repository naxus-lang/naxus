"""AOT checks for region lifetimes, allocation errors and slot reuse."""
from pathlib import Path
from tempfile import TemporaryDirectory
from subprocess import run
from split_build import clang_path
import os

compiler = "target/debug/naxus"
runtime = [f"runtime/naxus_{n}.c" for n in ("memory","list","map","rt","json")]
clang = [clang_path(), "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
         "-Wno-override-module"]
Path("out").mkdir(exist_ok=True)
with TemporaryDirectory(dir="out") as tmp:
    root = Path(tmp)
    main, ir, exe = root/"main.nx", root/"test.ll", root/"app"
    (root/"row.nx").write_text(Path("examples/allocators/row.nx").read_text())
    (root/"article.nx").write_text("struct Article { id: int; title: string; }")
    (root/"post.nx").write_text("struct Post { id: int; title: string; body: string; }")
    (root/"counter.nx").write_text(Path("examples/object/counter.nx").read_text())
    head = """import { Row } from './row.nx';
import { Article } from './article.nx';
import { Counter } from './counter.nx';
import { Post } from './post.nx';
class App { run() {
"""
    tail = " return 0.0; } }"

    def compile_case(body, opt):
        main.write_text(head+body+tail)
        run([compiler, "compile", main, "-o", ir], check=True)
        run(["llvm-as", ir, "-o", "/dev/null"], check=True)
        text=ir.read_text()
        for fn in ("malloc", "aligned_alloc", "free"):
            text=text.replace("@"+fn+"(", "@tracked_"+fn+"(")
        ir.write_text("".join(line.replace("{\n","sanitize_address {\n") if line.startswith("define ") else line
                              for line in text.splitlines(keepends=True)))
        run([*clang,opt,"-DNX_ALLOC_PROFILE","-include","scripts/track-alloc.h","scripts/track-alloc.c",
             ir,"scripts/allocator-provider.c",*runtime,"-o",exe],check=True)

    def check(stdout="", error="", at=0):
        p=run([exe],env=dict(os.environ,NX_FAIL_AT=str(at)),capture_output=True,text=True,timeout=10)
        assert p.returncode==int(bool(error)) and p.stdout==stdout, p
        assert p.stderr.endswith("remaining=0 live=0\n") and error in p.stderr,p
        return int(p.stderr.split("allocations=")[1].split()[0])

    run([*clang,"-O1","scripts/test-json-alloc.c",*runtime[:-1],"-o",exe],check=True)
    run([exe],check=True)
    for opt in ("-O0","-O2"):
        run([*clang,opt,"scripts/test-list-layout.c",*[f for f in runtime if f != "runtime/naxus_list.c"],
             "-o",exe],check=True)
        run([exe],check=True)
        # Cross the initial capacity and fail each string, row and buffer allocation.
        compile_case("""
        let posts = new List<Post> {};
        for (let i = 0; i < 9; i = i + 1) {
          posts.add(new Post { id: i, title: "title", body: "body" });
        }
        """,opt)
        count=check()
        assert count == 31, count  # bootstrap, list, 9 * (2 strings + row), 2 buffers
        for i in range(1,count+1):
            check(error="OutOfMemoryError",at=i)
        compile_case("""
        let posts = new List<Post> {};
        let original = new Post { id: 1, title: "first", body: "retained" };
        posts.add(original);
        posts.add(new Post { id: 2, title: original.title, body: "second" });
        let last = posts.pop();
        console.log(last.title);
        console.log(last.body);
        console.log(posts[0].body);
        console.log(original.title);
        """,opt)
        check("first\nsecond\nretained\nfirst\n")
        app = ir.read_text().split("define double @App_run(",1)[1].split("}",1)[0]
        assert app.count("call void @nx.copy.Post(") == 1
        compile_case("""
        Arena.with(a => {
          let xs = a.list<int>();
          let rows = a.list<Row>(1);
          for (let i = 0; i < 500; i = i + 1) {
            xs.add(i);
            rows.add(new Row { id: i });
          }
          console.log(xs[499]);
          console.log(rows[499].id);
        });
        """,opt)
        count=check("499\n499\n")
        # Include bootstrap and each later allocation.
        for i in range(1,count+1):
            check(error="OutOfMemoryError",at=i)
        compile_case("""
        Arena.with(a => {
          let c = a.object<Counter>({ count: 1.0, label: "old" });
          c.rename("new");
          let labels = a.list<string>();
          labels.add(c.name());
          labels[0] = "next";
          console.log(labels.pop());
          let articles = a.list<Article>();
          let map = a.map<string, Article>();
          articles.add(new Article { id: 1, title: "first" });
          map.set("key", articles[0]);
          let copy = articles.pop();
          console.log(copy.title);
          console.log(map["key"].id);
          Arena.with(b => {
            let other = b.list<Row>();
            other.add(new Row { id: 3 });
            console.log(other[0].id);
          });
        });""",opt)
        check("next\nfirst\n1\n3\n")
        compile_case("Arena.with(32, a => { let rows = a.list<Row>(100); });",opt)
        check(error="OutOfMemoryError")
        compile_case("""
        Pool.with<Row>(1, p => {
          let old = p.insert(new Row { id: 1 });
          p.remove(old);
          let fresh = p.insert(new Row { id: 2 });
          if (p.remove(old)) { console.log(0); }
          Pool.with<Row>(1, q => {
            let entry = q.insert(new Row { id: 3 });
            if (q.has(fresh)) { console.log(0); }
          });
          let row = p.get(fresh);
          console.log(row.id);
          let invalid = p.get(old);
        });""",opt)
        check("2\n","InvalidHandleError")
        compile_case("""
        Arena.with(a => {
          let c = a.object<Counter>({ count: 1.0, label: "alive" });
          let xs = a.list<string>();
          xs.add(c.name());
          throw new Article { id: 1, title: xs[0] };
        });""",opt)
        check(error="unhandled error")
        compile_case("""
        let before = new List<int> {};
        before.reserve(40);
        Arena.with<Buffer>(a => {
          let rows = a.list<Row>(2);
          rows.add(new Row { id: 64 });
          before.add(rows[0].id);
        });
        Arena.with(parent => {
          for (let i = 0; i < 100; i = i + 1) {
            parent.withFrame(f => {
              let ints = f.list<int>();
              ints.reserve(40);
              ints.add(i);
              if (i == 99) { console.log(ints[0]); }
            });
          }
        });
        console.log(before[0]);
        """,opt)
        assert check("99\n64\n") < 12
        compile_case("let xs = new List<int> {}; xs.reserve(9223372036854775807);",opt)
        check(error="AllocationSizeError")
        compile_case("""
        Pool.with<Row>(1, p => {
          let one = p.insert(new Row {id: 1});
          let two = p.insert(new Row {id: 2});
        });""",opt)
        check(error="PoolCapacityError")
    (root/"fallback.nx").write_text("""import { Interceptor } from 'stdlib/di/interceptor';
@Interceptor()
class Fallback { error(e: Error): int { return 42; } }""")
    head = """import { UseInterceptor } from 'stdlib/di/use-interceptor';
import { Fallback } from './fallback.nx';
class App {
  constructor(private fallback: Fallback) {}
  @UseInterceptor(Fallback)
  load(): int {
    Arena.with(64, a => { let xs = a.list<int>(1000); });
    return 1;
  }
  run() {"""
    compile_case("console.log(this.load());","-O2")
    check("42\n")
    head = """import { Row } from './row.nx';
import { Article } from './article.nx';
class App { run() {"""
    for body in [
        "Arena.with(a => { let x = a.list<Row>(); return x; });",
        "Arena.with(a => { let x = a.list<Row>(); let y = x; });",
        "Arena.with(a => { let x = a.list<Row>(); a.reset(); });",
        "Arena.with(a => { let x = a.list<Row>(); let y = &x[0]; x.pop(); console.log(y.id); });",
        "Arena.with(a => { let x = a.list<Row>(); }); console.log(x.length());",
        "Arena.with(a => { let x = a.list<Row>(); let y = &x[0]; x.reserve(100); console.log(y.id); });",
        "Arena.with(256, a => { a.withFrame(f => {}); });",
        "Arena.with(a => { a.withFrame(f => { let x = f.list<Row>(); }); console.log(x.length()); });",
        "Pool.with<Article>(1, p => {});",
        "Pool.with<Row>(0, p => {});",
        "Pool.with<Row>(1, p => { let x = p.insert(3); });",
        "Pool.with<Row>(1, p => { let x = p.get(1); let y = &p.get(1); });",
    ]:
        main.write_text(head+body+tail)
        for verb in ("check","compile"):
            p=run([compiler,verb,main],capture_output=True,text=True)
            assert p.returncode and "panicked" not in p.stderr,(verb,body,p)
    print("allocator AOT, fault injection, cleanup, pool reuse and 12 rejection cases passed")
