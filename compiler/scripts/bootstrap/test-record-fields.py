"""Check native field expansion and namespace folding with an installed Naxus SDK."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument

ROOT = Path(__file__).resolve().parents[2]
CLANG = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
ROW = "import { Row } from './row.nx';"
TABLES = "import { Tables } from './schema/tables.nx';"


def run(*args, status=0, **kwargs):
    p = subprocess.run(args, text=True, capture_output=True, timeout=30, **kwargs)
    assert p.returncode == status, (args, p.returncode, p.stdout[:500], p.stderr[:500])
    return p


def program(body, imports=ROW, helpers=""):
    return f"{imports}\nclass App {{ {helpers} run() {{ {body} return 0.0; }} }}"


def track(work, ir, expected):
    copy = work / "tracked.ll"
    shutil.copy(ir, copy)
    instrument(copy)
    binary = work / "tracked"
    for opt in ("-O0", "-O2"):
        run(*CLANG, "-Wno-override-module", opt, "-fsanitize=address", "-DNX_ALLOC_PROFILE",
            "-include", "scripts/track-alloc.h", "scripts/track-alloc.c", copy,
            "runtime/naxus_rt.c", "runtime/naxus_list.c", "-o", binary, cwd=ROOT)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        ok = run(binary, env=env)
        assert ok.stdout == expected and ok.stderr.endswith("remaining=0 live=0\n"), ok
        count = int(re.search(r"allocations=(\d+)", ok.stderr)[1])
        assert count > 0
        for i in range(1, count + 1):
            env["NX_FAIL_AT"] = str(i)
            fail = run(binary, env=env, status=1)
            assert "OutOfMemoryError" in fail.stderr and fail.stderr.endswith("remaining=0 live=0\n"), (i, fail)
        print(opt, count, "allocation failures rolled back")


def check(work, sdk):
    driver = sdk / "bin/naxus-compiler"
    packages = sdk / "packages"
    entry = work / "main.nx"

    def execute(name, source, expected):
        entry.write_text(source)
        run(driver, "check", entry, packages)
        for mode in ("debug", "release"):
            dest = work / (name + "-" + mode)
            run(driver, "build", entry, sdk, dest, *(["--release"] if mode == "release" else []))
            p = run(dest / "naxus")
            assert p.stdout == expected, (name, mode, p)
        if name == "owned":
            track(work, dest / "main.ll", expected)
        if name == "namespaces":
            ir = (dest / "main.ll").read_text()
            for symbol in ("@nx_app_select", "@nxpq_", "@PQexec"):
                assert symbol not in ir, symbol
        print(name, "debug/release OK")

    rejected = 0

    def reject(source, message):
        nonlocal rejected
        entry.write_text(source)
        ir = work / "invalid.ll"
        p = run(driver, "compile", entry, packages, ir, status=1)
        assert not ir.exists() and message in p.stdout + p.stderr, (source, p)
        rejected += 1

    (work / "row.nx").write_text("struct Row { label?: string; id: int; enabled: boolean; total: decimal; score: double; }")
    (work / "other.nx").write_text("struct Other { title: string; count: int; }")
    (work / "group.nx").write_text("struct Group { tags: List<string>; }")
    (work / "color.nx").write_text("enum Color { Red; Green; }")
    (work / "box.nx").write_text("struct Box<T> { wrapped: T; }")
    execute("closed", program("""
        let i = 0;
        let box = Fields.map<Box<int>>(Field.index);
        console.log(box.wrapped, Fields.name<Box<int>>(i), Fields.kind<Box<boolean>>(i));
        console.log(this.width(box));
    """, "import { Box } from './box.nx';",
        "width<T>(item: T): int { return Fields.count<T>(); }"), "0\nwrapped\nboolean\n1\n")
    execute("metadata", program("""
        for (let i = -1; i < Fields.count<Row>() + 1; i = i + 1) {
          console.log("[" + this.describe<Row>(i) + "]");
        }
        let j = 0;
        console.log(this.describe<Other>(j), this.count<Other>(), this.count<Row>(), Fields.kind<Group>(j));
    """, ROW + "\nimport { Other } from './other.nx';\nimport { Group } from './group.nx';", """
        describe<T>(column: int): string { return Fields.name<T>(column) + ":" + Fields.kind<T>(column); }
        count<T>(): int { return Fields.count<T>(); }
    """), "[:]\n[label:string]\n[id:int]\n[enabled:boolean]\n[total:decimal]\n[score:double]\n[:]\ntitle:string\n2\n5\nList\n")
    execute("mapped", program("""
        let row: Row = this.read<Row>();
        if (row.label != null) { return 1.0; }
        if (row.enabled) { return 2.0; }
        console.log(row.id, row.total, row.score);
        let second = Fields.map<Other>(Field.value(false, Field.name + Field.kind, Field.index, bad, bad, bad));
        console.log(second.title, second.count);
    """, ROW + "\nimport { Other } from './other.nx';", """
        read<T>(): T { return Fields.map<T>(Field.value(Field.nullable, Field.name, Field.index, 2.5, 3.75m, Field.nullable)); }
    """), "1\n3.75\n2.5\ntitlestring\n1\n")
    (work / "pair.nx").write_text("struct Pair { first: string; second?: string; }")
    execute("owned", program("""
        let rows = new List<Pair> {};
        for (let i = 0; i < 3; i = i + 1) {
          rows.add(Fields.map<Pair>(Field.value(i == 1, Field.name + "!", 0, 0.0, 0m, false)));
        }
        if (rows[0].second == null) { return 1.0; }
        if (rows[1].second != null) { return 2.0; }
        console.log(rows[2].first);
    """, "import { Pair } from './pair.nx';"), "first!\n")
    (work / "values.nx").write_text("struct Values { text?: string; i?: int; f?: double; d?: decimal; flag?: boolean; }")
    execute("nulls", program("""
        let zero = 0;
        let absent = Fields.map<Values>(Field.value(true, "", 1 / zero, 0.0, 0m, false));
        let present = Fields.map<Values>(Field.value(false, "", 0, 0.0, 0m, false));
        if (absent.text != null) { return 1.0; }
        if (absent.i != null) { return 2.0; }
        if (absent.f != null) { return 3.0; }
        if (absent.d != null) { return 4.0; }
        if (absent.flag != null) { return 5.0; }
        if (present.text == null) { return 6.0; }
        if (present.i == null) { return 7.0; }
        if (present.f == null) { return 8.0; }
        if (present.d == null) { return 9.0; }
        if (present.flag == null) { return 10.0; }
        console.log("valid");
    """, "import { Values } from './values.nx';"), "valid\n")
    for expr, message in [
        ("Fields.count<int>()", "concrete struct"),
        ("Fields.count<Row>(0)", "without arguments"),
        ("Fields.name<Row>(0)", "int variable"),
        ("Fields.kind<Row>(wrong)", "int variable"),
        ("Fields.kind<Row>()", "one Fields argument"),
        ("Fields.map<Row>(Fields.map<Row>(Field.index))", "nested Fields.map"),
        ("Fields.map<Row>(Field.value(false, 1))", "six Field.value"),
        ('Fields.map<Row>(Field.value(false, "x", false, 1.0, 2m, true))', "field type mismatch"),
        ('Fields.map<Row>(Field.value(1, "", 1, 1.0, 2m, true))', "boolean missing"),
    ]:
        reject(program(f'let wrong = "0"; let v = {expr};'), message)
    reject(program("let v = Fields.count<Color>();", "import { Color } from './color.nx';"), "concrete struct")
    reject(program("let v = Fields.map<Group>(Field.index);", "import { Group } from './group.nx';"), "unsupported Fields.map")

    errors = work / "errors.nx"
    names = "import { Errors } from './errors.nx';\nimport { Labels } from './labels.nx';"
    errors.write_text('namespace Errors { const Missing = "項目なし"; const Empty = ""; }')
    (work / "labels.nx").write_text('namespace Labels { const Missing = "未登録"; }')
    execute("strings", program("""
        let a = Errors.Missing;
        let b: string = Labels.Missing;
        console.log(a, b, "[" + Errors.Empty + "]");
    """, names), "項目なし\n未登録\n[]\n")
    reject(program("console.log(Errors.Unknown);", names), "unknown namespace constant Errors.Unknown")
    reject(program('Errors.Missing = "x";', names), "cannot reassign namespace constant Errors.Missing")
    errors.write_text('namespace Errors { const Missing = "x"; const Missing = "y"; }')
    reject(program("console.log(Errors.Missing);", names), "duplicate namespace member")
    errors.write_text('namespace Errors { const Missing = make(); }')
    reject(program("console.log(Errors.Missing);", names), "invalid namespace constant")

    shutil.copytree(ROOT / "examples/pg/schema", work / "schema")
    original = (work / "schema/tables.nx").read_text()
    (work / "more.nx").write_text(original.replace("Tables", "More").replace('"users"', '"people"'))
    execute("namespaces", program("""
        let alias = Tables.users;
        let other = More.users;
        console.log(Tables.users.sqlIdentifier, alias.sqlIdentifier, other.sqlIdentifier);
        console.log(alias.id._brand, Tables.users.name._brand);
        if (true) { let local = other; console.log(local.sqlIdentifier); }
    """, TABLES + "\nimport { More } from './more.nx';"), "users\nusers\npeople\n0\n1\npeople\n")
    reject(program("let a = Tables.users; a = 1;", TABLES), "cannot reassign")
    reject(program("let a = Tables.users; console.log(a);", TABLES), "runtime value")
    reject(program("let a: int = Tables.users;", TABLES), "alias annotation")
    reject(program("console.log(Tables.users);", TABLES), "runtime value")
    reject(program("console.log(Tables.users.id);", TABLES), "constant scalar")
    reject(program("console.log(Tables.users.typo);", TABLES), "constant scalar")
    reject(program("if (true) { let a = Tables.users; } console.log(a.sqlIdentifier);", TABLES), "未定義")
    reject(program("console.log(users.sqlIdentifier);", TABLES), "未定義")
    reject(program("console.log(More.users.sqlIdentifier);", TABLES), "未定義")
    for change in ['name: Schema.missing()', 'name: Schema.integer(1)', 'id: Schema.text()',
                   'sqlIdentifier: Schema.text()', 'name: read()']:
        (work / "schema/tables.nx").write_text(original.replace("name: Schema.text()", change))
        reject(program("console.log(Tables.users.sqlIdentifier);", TABLES), "invalid namespace constant")
    (work / "schema/tables.nx").write_text(original.replace("const users", "const users = 1; const users"))
    reject(program("let a = Tables.users;", TABLES), "duplicate namespace member")
    (work / "schema/tables.nx").write_text(original)

    # Exercise the same type inference without any package names or ORM fields.
    def rename(source):
        for old, new in [("column-defs", "inputs"), ("column-def", "input"), ("column", "item"),
                         ("pg-table", "catalog"), ("schema.nx", "factory.nx"),
                         ("ColumnDefs", "Inputs"), ("ColumnDef", "Input"), ("Column", "Item"),
                         ("PgTable", "Catalog"), ("Schema", "Factory"), ("sqlIdentifier", "title"),
                         ("table<", "build<"), ("table(", "build("), ("integer(", "number(")]:
            source = source.replace(old, new)
        return source

    for file in ["column-def", "column-defs", "column", "pg-table", "schema"]:
        text = rename((ROOT / "packages/@naxus/orm" / (file + ".nx")).read_text())
        if file == "column":
            text = text.replace("_brand: int;", "order: int; key: string; active: boolean; weight: double;")
        if file == "schema":
            text = text.replace("_brand: index", 'order: index, key: key, active: true, weight: 1.5')
        (work / rename(file + ".nx")).write_text(text)
    (work / "data.nx").write_text(rename(original).replace("@naxus/orm/", "./").replace("Tables", "Data"))
    custom = program("""
        let spec = Data.users;
        if (spec.name.active) { console.log(spec.title, spec.name.order, spec.id.key, spec.id.weight); }
    """, "import { Data } from './data.nx';")
    execute("independent", custom, "users\n1\nid\n1.5\n")
    factory = (work / "factory.nx").read_text()
    for before, after in [("title: name", 'title: "fake"'), ("key: key", "key: index"),
                          ("order: index", "order: other()"), ("Item<Name, _>", "Item<Row, _>"),
                          ("return new Catalog", 'console.log("impure"); return new Catalog')]:
        assert before in factory
        (work / "factory.nx").write_text(factory.replace(before, after))
        reject(custom, "invalid namespace constant")
    (work / "factory.nx").write_text(factory)

    # The same pair of scalar slots can describe different nominal inputs.
    # The payload shape does not pick an overload, and no table API is used.
    for tag in ("Alpha", "Beta"):
        (work / (tag.lower() + ".nx")).write_text("struct " + tag + " { slot: int; }")
    (work / "item.nx").write_text("struct Item<N, T> { order: int; key: string; }")
    tags = "import { Alpha } from './alpha.nx';\nimport { Beta } from './beta.nx';\n"
    typed = factory.replace("namespace Factory {", """namespace Factory {
      left(): Input<Alpha> { return new Input<Alpha> { sqlType: "title" }; }
      right(): Input<Beta> { return new Input<Beta> { sqlType: "title" }; }""")
    (work / "factory.nx").write_text(tags + typed.replace(", active: true, weight: 1.5", ""))
    (work / "data.nx").write_text("""import { Factory } from './factory.nx';
namespace Data {
  const pair = Factory.build("pair", { first: Factory.left(), last: Factory.right() });
}""")
    reader = work / "reader.nx"
    code = tags + """import { Item } from './item.nx';
class Reader {
  label(field: Item<string, Alpha>): string { return "A/" + field.key; }
  label(field: Item<string, Beta>): string { return "B/" + field.key; }
}"""
    reader.write_text(code)
    separate = program("""
        let item = Data.pair;
        console.log(this.reader.label(item.first));
        console.log(this.reader.label(Data.pair.last));
    """, "import { Data } from './data.nx';\nimport { Reader } from './reader.nx';",
        "constructor(private reader: Reader) {}")
    execute("nominal", separate, "A/first\nB/last\n")
    reader.write_text(code.replace("label(field: Item<string, Beta>", "other(field: Item<string, Beta>"))
    reject(separate, "mapped field type mismatch")
    reader.write_text(code)
    for invalid in ("struct Beta { slot: List<string>; }", "struct Beta<T> { slot: int; }",
                    "struct Beta { slot?: int; }", "struct Beta { slot: int = 0; }"):
        (work / "beta.nx").write_text(invalid)
        reject(program("let item = Data.pair;", "import { Data } from './data.nx';"),
               "invalid namespace constant")

    for file in ("maker.nx", "picker.nx"):
        shutil.copy(ROOT / "examples/projection" / file, work)
    projection = (ROOT / "examples/projection/main.nx").read_text().replace("../pg/schema/", "./schema/")
    execute("projection", projection, "users:id,name\n")
    execute("alias", projection.replace("Tables.users", "ref").replace("return this.", "let ref = Tables.users; return this."), "users:id,name\n")
    print(rejected, "invalid programs rejected without producing IR")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        check(Path(tmp).resolve(), Path(sys.argv[1]).resolve())
