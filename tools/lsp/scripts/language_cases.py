"""Inputs retained from the compiler-facing LSP tests. Run outside compiler/naxus.toml."""
from pathlib import Path
import shutil

COMPILER = Path(__file__).resolve().parents[3] / "compiler"
EXAMPLES = """.
struct map kv http pg pg-http json-list projection object generics async async-state
async-clock async-events destructure generic-factory di-scopes strings enums generic-methods
arrays references views allocators io io/fallback io/pcm compiler-mini/file cqrs-strict/export
ffi decimal numeric compiler-mini cqrs-basic cqrs cqrs-strict cqrs-strict/http web web-pg""".split()


def cases(root):
    for call in ("substring(0, 4)", "scalarIndex(true)", "indexOf(0)"):
        yield "string-" + call, 'class App { run() {\n    let value = "記事𠮷".' + call + ';\nreturn 0.0; } }'
    (root/"mode.nx").write_text("enum Mode { All; Title(string); }")
    for i, expr in enumerate(("match (Mode.All) { .All => {} }",
                              "match (Mode.All) { .Title(s) => {} .Title(_) => {} }",
                              "match (Mode.All) { .Unknown => {} }", "let x = Mode.Title(42);")):
        yield f"enum-{i}", """import { Mode } from './mode.nx';
class App { run() {
    let note = "記事𠮷"; """ + expr + "\nreturn 0.0; } }"
    for call in ("same(u8(1), 2)", "same<int,int>(1, 2)", "empty()", "add(true)"):
        yield "generic-" + call, """class App {
  same<T>(x:T, y:T):T {return x;}
  empty<T>():List<T> {return new List<T> {};}
  add<T>(x:T):T {return x+x;}
  run() {
    let result = this.CALL;
    return 0.0;
  }
}""".replace("CALL", call)
    for i, stmt in enumerate(("let b: Array<int, 2> = a;", "let b = [1, true];", "let b = a[1];",
                              "let b = a.slice(0, 1); a[0] = 2; console.log(b[0]);")):
        yield f"array-{i}", "class App { run() { let a = [1];\n" + stmt + "\nreturn 0.0; } }"
    yield "loans", "class App { run() {\nlet x=1; let r=&x;\nlet w=&mut x; console.log(*r); return 0.0; } }"
    (root/"probe-ffi.nx").write_text('extern "C" function probe(n:CInt):void;')
    # CInt supplies the i32 constraint for an untyped literal (#14). A value
    # already typed as u32 must still fail the C argument check.
    for name, value in (("ffi", "1"), ("ffi-min", "-2147483648"), ("ffi-max", "2147483647"),
                        ("ffi-underflow", "-2147483649"), ("ffi-overflow", "2147483648"),
                        ("ffi-type", "u32(1)")):
        yield name, "import { probe } from './probe-ffi.nx'; class App { run(){probe(" + value + ");return 0.0;} }"
    yield "width-alias", "class App {run(){let a:i32=2147483647;let b:int=a;let c:i32=b;return double(c);}}"
    yield "width-wide", "class App {run(){let a:i64=9007199254740993;console.log(a);return 0.0;}}"
    for name, value in (("width-overflow", "2147483648"), ("width-underflow", "-2147483649")):
        yield name, 'class App {run(){let s="𐐀";let n=' + value + ';return 0.0;}}'
    yield "observable", "class App {run(){let s=new Subject<int>();let o:Observable<int> = s;o.next(1);return 0.0;}}"
    yield "parse", "class App { run() { return +; } }\n"
    (root/"worker.nx").write_text("class Worker { work(){ let values = new List<int> {}; return 1.0; } }")
    yield "effect", """import { Worker } from './worker.nx';
class App { constructor(private worker: Worker) {}
@Requires("os","runtime") run() { return this.worker.work(); } }"""
    (root/"guard.nx").write_text("@decorator() class Guard { compose(t: ClassRef) { t.allowDependencies(); } }")
    (root/"store.nx").write_text("class Store {}")
    service = root/"service.nx"
    service.write_text("""import { Guard } from './guard.nx'; import { Store } from './store.nx';
@Guard() class Service {
 constructor(private store: Store) {}
}""")
    imported = "import { Service } from './service.nx'; class App { constructor(private s: Service) {} run(){return 0.0;} }"
    yield "di", imported
    service.write_text('class Service { test(): void { console.log("日本語𠮷"); let x: int = "error"; } }')
    yield "imported", imported
    (root/"tag.nx").write_text("@decorator() class Tag {}")
    service.write_text("import { Tag } from './tag.nx'; @Tag() class Service {}")
    yield "warning", imported
    nullable = COMPILER/"rust-compiler/tests/fixtures/nullable-assignment"
    shutil.copyfile(nullable/"row.nx", root/"row.nx")
    yield "nullable", (nullable/"main.nx").read_text()
    holder = root/"pair.nx"
    ffi = root/"test-ffi.nx"
    for path in (holder, ffi):
        shutil.copyfile(COMPILER/"scripts/io"/path.name, path)
    shutil.copyfile(COMPILER/"packages/@naxus/io/native-resource.nx", root/"native-resource.nx")
    ffi.write_text(ffi.read_text().replace("@naxus/io/native-resource", "./native-resource.nx"))
    handle = """import { Pair } from './pair.nx'; import { test_new } from './test-ffi.nx';
class App { run() { let a = new Pair { first: test_new(1), last: test_new(2) };
let b = a; console.log(b.id()); return 0.0; } }"""
    yield "handle-ok", handle
    yield "handle-move", handle.replace("b.id()", "a.id()")
    for name, path, old, new in [
        ("handle-type", holder, "test_id(this.first)", "other_id(this.first)"),
        ("handle-drop", holder, "return test_id", "test_drop(this.first); return test_id"),
        ("handle-release", ffi, "test_drop(probe: NativeHandle<Probe>", "test_drop(probe: native"),
    ]:
        saved = path.read_text()
        assert old in saved, name
        path.write_text(saved.replace(old, new))
        yield name, handle
        path.write_text(saved)
