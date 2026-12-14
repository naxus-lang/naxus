"""Run generated LLVM under ASan and count allocations, including on throw."""
import sys
from pathlib import Path
from shutil import copytree
from subprocess import run
from tempfile import TemporaryDirectory

suite = sys.argv[1]
work = TemporaryDirectory(dir="out")
root = Path(work.name)
main = root / "main.nx"
compiler = "target/debug/naxus"
runtime = ["runtime/naxus_" + name + ".c" for name in ("rt", "map", "list", "json")]


def put(file, source):
    (root / file).write_text(source)


def reject(source, reason):
    main.write_text(source)
    for verb in ("check", "compile"):
        result = run([compiler, verb, main], capture_output=True, text=True)
        assert result.returncode and reason in result.stderr, (verb, result, source)


def execute(source, expected, code=0):
    main.write_text(source)
    ir, exe = root / "test.ll", root / "test"
    for flags in [[], ["--di-stack"]]:
        run([compiler, "compile", main, "-o", ir, *flags], check=True)
        run(["llvm-as", ir, "-o", "/dev/null"], check=True)
        text = ir.read_text()
        ir.write_text(text.replace("@malloc(", "@tracked_malloc(").replace("@free(", "@tracked_free("))
        run(["clang", "-fsanitize=address", "-Wno-override-module", "-include", "scripts/track-alloc.h",
             ir, "scripts/track-alloc.c", *runtime, "-o", exe], check=True)
        result = run([exe], text=True, capture_output=True)
        assert result.returncode == code and result.stdout == expected, result
        assert "live=0\n" in result.stderr, result
    return text


if suite == "compiler-mini":
    copytree("examples/compiler-mini", root, dirs_exist_ok=True)
    app = main.read_text()
    execute(app, "x = 1 + 2\n")
    for expr, output, code in [
        ("let foo7=12+34;", "foo7 = 12 + 34\n", 0),
        ("let x = 1 + ;", "syntax error at\n12\n", 1),
        ("let x = 1 ? 2;", "syntax error at\n10\n", 1),
    ]:
        execute(app.replace("let x = 1 + 2;", expr), output, code)

elif suite == "strings":
    execute("""class App {
      read(s: string): void {
        console.log(s.length()); console.log(s.byteLength());
        for (let i = 0; i < s.length(); i = i + 1) { console.log(s.charAt(i)); }
        console.log(s.charAt(0)); console.log(s.charAt(0 - 1)); console.log(s.charAt(3));
      }
      run() { this.read("A日𐐀"); console.log("".length()); return 0.0; }
    }""",
            "3\n8\nA\n日\n𐐀\nA\n\n\n0\n")
    reject('class App { run(){ "x".charAt(0.0); return 0.0; } }', "charAt")

elif suite == "returns":
    put("row.nx", "struct Row { name: string; }")
    put("box.nx", "struct Box<T> { value: T; }")
    text = execute("""import { Row } from './row.nx';
    import { Box } from './box.nx';
    class App {
      make(): Row { return new Row { name: "name" }; }
      direct() { return this.make(); }
      early(ok: boolean): Row {
        let row = this.make();
        if (ok) { return row; }
        return this.make();
      }
      named(): Row { let row = this.make(); return row; }
      boxed(): Box<Row> { return new Box<Row> { value: this.make() }; }
      rows(): List<Row> {
        let rows: List<Row> = new List<Row> {};
        rows.add(this.direct()); rows.add(this.named()); return rows;
      }
      byName(): Map<string, Row> {
        let values: Map<string, Row> = new Map<string, Row> {};
        values.set("a", this.make()); return values;
      }
      label() {
        let names = new Map<string, string> { ("key", "kept") };
        return names.get("key");
      }
      append(values: List<Row>, map: Map<string, Row>): void { values.add(map["a"]); }
      run() {
        this.early(true);
        this.early(false);
        let label = this.label();
        if (label == null) { return 1.0; }
        console.log(label);
        let rows = this.rows();
        this.append(rows, this.byName());
        console.log(Json.encode(rows)); console.log(this.rows().length());
        console.log(this.byName()["a"].name);
        let b = this.boxed(); console.log(b.value.name);
        return 0.0;
      }
    }""", 'kept\n[{"name":"name"},{"name":"name"},{"name":"name"}]\n2\nname\nname\n')
    for method in ("named", "direct"):
        body = text.split("define ptr @App_" + method + "(")[1].split("}")[0]
        assert "call ptr @App_make(ptr %this, ptr %nx.out" in body and "alloca" not in body, body
    for method, reason in [
        ("bad(v: List<int>) { return v; }", "所有権"),
        ("bad(v: Map<string, int>) { return v; }", "所有権"),
        ("bad() { return this.bad(); }", "再帰"),
        ("bad(v: boolean): double { if (v) { return 0.0; } }", "全ての経路"),
        ("bad(v: boolean): List<int> { if (v) { return new List<int> {}; } }", "全ての経路"),
    ]:
        reject("class App { " + method + " run(){ return 0.0; } }", reason)

elif suite == "ownership":
    put("author.nx", "struct Author { active: boolean; name: string; tags: List<string>; }")
    put("row.nx", """import { Author } from './author.nx';
        struct Row { flag: boolean; author: Author; meta: Map<string, string>; note?: string; }""")
    imports = """import { Row } from './row.nx';
    import { Author } from './author.nx';
    """
    execute(imports + """class App {
      row(): Row {
        return new Row { flag: true, author: new Author { active: true, name: "alice", tags: new List<string> {} },
                         meta: new Map<string, string> { ("a","old") } };
      }
      run() {
        let rows = new List<Row> {};
        let x = this.row();
        let a = x.author;
        a.tags.add("first");
        rows.add(x);
        a.tags.add("other");
        x.meta.set("a", "new");
        let saved = rows[0].author;
        let copy = rows[0];
        let map = new Map<string, Row> {};
        map.set("key", copy);
        rows[0] = x;
        let last = rows.pop();
        let entry = map["key"];
        map.set("key", x);
        map.delete("key");
        console.log(saved.tags.length()); console.log(saved.name);
        console.log(copy.meta["a"]); console.log(entry.meta["a"]);
        console.log(last.meta["a"]);
        return 0.0;
      }
    }""", "1\nalice\nold\nold\nnew\n")
    put("group.nx", """import { Author } from './author.nx';
        struct Group { users: List<Author>; byName: Map<string, Author>; optional?: List<int>; }""")
    execute("""import { Group } from './group.nx';
    import { Author } from './author.nx';
    class App {
      run() {
        let author = new Author { active: true, name: "one", tags: new List<string> {} };
        author.tags.add("original");
        let group = new Group { users: new List<Author> {}, byName: new Map<string, Author> {} };
        group.users.add(author);
        group.byName.set("one", author);
        let items = new List<Group> {};
        items.add(group);
        group.users.pop();
        group.byName.delete("one");
        let saved = items[0];
        items.pop();
        let user = saved.users[0];
        let found = saved.byName["one"];
        console.log(user.tags[0]); console.log(found.tags[0]);
        return 0.0;
      }
    }""", "original\noriginal\n")
    put("fault.nx", "struct Fault { message: string; }")
    put("partial.nx", "struct Partial { name: string; tags: List<int>; last: string; }")
    put("holder.nx", "object Holder { private name: string; private tags: List<int>; private last: string; }")
    reject("""import { Partial } from './partial.nx';
    class App {
      bad(items: List<int>) {
        return new Partial { name: "start", tags: items, last: "end" };
      }
      run() { return 0.0; }
    }""", "借用中")
    for init in ['new Partial { name: "start", tags: new List<int> {}, last: this.fail() }',
                 'new Holder { name: "start", tags: new List<int> {}, last: this.fail() }',
                 'new Map<string, string> { ("a", "saved"), ("b", this.fail()) }']:
        execute("""import { Fault } from './fault.nx';
        import { Partial } from './partial.nx';
        import { Holder } from './holder.nx';
        class App {
          fail(): string { throw new Fault { message: "oops" }; }
          run() { let v = INIT; return 0.0; }
        }""".replace("INIT", init), "", 1)
else:
    raise ValueError(suite)

print(suite + " passed in arena and stack modes, live=0")
