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


def expect_numeric_trap(expr):
    # Exercise the generated guard at -O2. Redirect the trap to a distinct
    # exit code to avoid OS crash reports for expected failures.
    main.write_text(f"""class App {{
      test(by: int): int {{ return int({expr}); }}
      run() {{ console.log(this.test(256)); return 0.0; }}
    }}""")
    ir, exe = root / "trap.ll", root / "trap"
    run([compiler, "compile", main, "-o", ir], check=True)
    run(["llvm-as", ir, "-o", "/dev/null"], check=True)
    ir.write_text(ir.read_text().replace("call void @llvm.trap()", "call void @_Exit(i32 86)")
                  + "\ndeclare void @_Exit(i32) noreturn\n")
    run(["clang", "-O2", "-Wno-override-module", ir, *runtime, "-o", exe], check=True)
    result = run([exe], capture_output=True)
    assert result.returncode == 86, (expr, result)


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

elif suite == "decimal":
    copytree("examples/decimal", root, dirs_exist_ok=True)
    app = main.read_text()
    execute(app, "0.3\n65.84\n0.125\n0.33\n-1.01\n")
    put("amount.nx", "struct Amount { value: decimal; }")
    put("ledger.nx", "struct Ledger { amounts: List<decimal>; byName: Map<string, decimal>; total: decimal; }")
    prefix = """import { Amount } from './amount.nx';
    import { Ledger } from './ledger.nx';
    """
    execute(prefix + """class App {
      run() {
        let x = 9999999999999999.99m * 9999999999.99999999m;
        console.log(x);
        let bill = new Amount { value: x };
        let json = Json.encode(bill);
        console.log(json);
        let copy = Json.decode<Amount>(json);
        if (copy.value != x) { return 1.0; }
        let raw = Json.decode<Amount>('{"value":123456789012345678901234567890.123456789}');
        console.log(raw.value);
        let book = Json.decode<Ledger>('{"amounts":[1.00,"2.20"],"byName":{"a":"3.3"},"total":6.6}');
        let rows = new List<Ledger> {};
        rows.add(book);
        let vals = rows[0].amounts;
        vals.remove(1m);
        let found = vals.at(0);
        if (found == null) { return 2.0; }
        console.log(found);
        let map = rows[0].byName;
        map.set("b", vals.pop());
        let b = map.delete("b");
        if (b == null) { return 3.0; }
        console.log(map["a"] + b);
        let bad = Json.decode<Ledger>('{"amounts":[1,"12x"],"byName":{},"total":5}');
        if (Json.peekDecodeOk()) { return 4.0; }
        return 0.0;
      }
    }""", '99999999999999999800000000.0000000001\n{"value":"99999999999999999800000000.0000000001"}\n'
          '123456789012345678901234567890.123456789\n2.2\n5.5\n')
    execute("""class App {
      run() {
        if (1.0m != 1.00m) { return 1.0; }
        if (-1m >= 0m) { return 2.0; }
        if (0.000m != -0m) { return 3.0; }
        if (0.1m + 0.2m != 0.3m) { return 4.0; }
        let v = decimal("-000001.2300");
        v = v - 0.77m;
        console.log(v);
        console.log(decimal(18446744073709551615));
        console.log(1m / 0.0000000000000000000000000000000000000001m);
        console.log(1m.divide(6m, 32, RoundingMode.HalfUp));
        console.log(8.125m.round(2, RoundingMode.HalfEven));
        console.log(8.135m.round(2, RoundingMode.HalfEven));
        console.log((-1.25m).round(1, RoundingMode.HalfDown));
        console.log((-1.001m).round(2, RoundingMode.Floor));
        console.log((-1.001m).round(2, RoundingMode.Ceiling));
        console.log(9.999m.round(2, RoundingMode.Up));
        console.log((-2.9m).round(0, RoundingMode.Down));
        return 0.0;
      }
    }""", "-2\n18446744073709551615\n1" + "0"*40 + "\n0.16666666666666666666666666666667\n8.12\n8.14\n-1.2\n-1.01\n-1\n10\n-2\n")
    # Also compare generated code to an independent decimal implementation.
    # Keep source generation deterministic and avoid binary floats throughout.
    from decimal import Decimal, localcontext
    from random import Random
    rng = Random(95)
    expressions, expected = [], []
    def sample(expr, result):
        expressions.append(f"console.log({expr});")
        expected.append(format(result.normalize(), "f") if result else "0")

    with localcontext() as ctx:
        ctx.prec = 512
        for mode, rounding in [("HalfUp", "ROUND_HALF_UP"), ("HalfEven", "ROUND_HALF_EVEN"),
                               ("Floor", "ROUND_FLOOR"), ("Ceiling", "ROUND_CEILING"),
                               ("Down", "ROUND_DOWN"), ("Up", "ROUND_UP"), ("HalfDown", "ROUND_HALF_DOWN")]:
            for sign in [-1, 1]:
                a = Decimal(sign * rng.randrange(10**60, 10**90)).scaleb(-rng.randrange(100))
                b = Decimal(rng.choice([-1, 1]) * rng.randrange(1, 10**50)).scaleb(-rng.randrange(55))
                x, y = f"({a:f}m)", f"({b:f}m)"
                sample(f"{x} + {y}", a + b)
                sample(f"{x} - {y}", a - b)
                sample(f"{x} * {y}", a * b)
                sample(f"{x} / 128m", a / 128)
                places = rng.randrange(50)
                unit = Decimal(1).scaleb(-places)
                sample(f"{x}.round({places}, RoundingMode.{mode})", a.quantize(unit, rounding))
                sample(f"{x}.divide({y}, {places}, RoundingMode.{mode})", (a/b).quantize(unit, rounding))
        sample("1m / " + str(2**400) + "m", Decimal(1) / Decimal(2**400))
    execute("class App { run() { " + "\n".join(expressions) + " return 0.0; } }",
            "\n".join(expected) + "\n")
    for expr, code in [("1m / 0m",1), ("1m / 3m",2),
                       ("1m.divide(0m, 2, RoundingMode.HalfUp)",1), ('decimal("bad")',3),
                       ("1m.divide(3m, places, RoundingMode.Down)",4)]:
        source = prefix + app[:app.index("    console.log")] + """
        let result = this.calculate(-1);
        console.log(result);
        return 0.0;
      }
      calculate(places: int): decimal {
        let book = new Ledger { amounts: new List<decimal> {},
          byName: new Map<string, decimal> { ("a", 42m) }, total: EXPR };
        return book.total;
      }
    }"""
        execute(source.replace("EXPR", expr), str(code) + "\n", 1)
    execute("""class App {
      compute(x: decimal): decimal { return x / 0.3m; }
      run() {
        let amount: decimal = 3.000m;
        let answer = this.compute(amount);
        console.log(answer);
        let values = new List<decimal> {};
        values.add(1.00m);
        values.add(0.0m);
        values[1] = values[0] + 2m;
        let m = new Map<string, decimal> { ("fee", 0.5m) };
        let fee = m.get("fee");
        if (fee == null) { return 1.0; }
        console.log((values[1] - fee).round(0, RoundingMode.HalfEven));
        return 0.0;
      }
    }""", "10\n2\n")
    for expr, reason in [("1m + 1.0", "同型"), ("decimal(0.1)", "十進文字列"),
                         ("1m.round(-1, RoundingMode.Down)", "桁数"),
                         ("1m.round(2, RoundingMode.Unknown)", "丸め方法")]:
        reject("class App { run() { let v = " + expr + "; return 0.0; } }", reason)

elif suite == "numeric":
    copytree("examples/numeric", root, dirs_exist_ok=True)
    execute(main.read_text(), "42\n128\n7\n3\n-2\n")
    ir = execute("""class App {
      shift(v: u8, by: i64): u8 { return v << by; }
      run() {
        console.log(u8(255) + u8(1));
        console.log(i32(2147483647) + i32(1));
        console.log(u32(0) - u32(1));
        console.log(~u8(0b1010));
        console.log(1 | 2 ^ 3 & 4 << 1 + 1);
        console.log(0xffffffffffffffff);
        console.log(18446744073709551615 / u64(2));
        console.log(u64(-1) >> 63);
        console.log(i64(-9223372036854775808) >> 63);
        console.log(i32(-17) % i32(5));
        console.log(u32(-1) % u32(4));
        console.log(int(f32(-3.75)));
        console.log(u8(f32(400.0)));
        console.log(int(f32(16777217)));
        console.log(this.shift(u8(1), 7));
        if (u64(-1) <= u64(0)) { return 1.0; }
        if (i32(-1) >= i32(0)) { return 2.0; }
        return 0.0;
      }
    }""", "0\n-2147483648\n4294967295\n245\n3\n18446744073709551615\n"
          "9223372036854775807\n1\n-1\n-2\n3\n-3\n255\n16777216\n128\n")
    assert "icmp uge i64 %by, 8" in ir and "call void @llvm.trap()" in ir
    execute("""class App {
      bytes(): List<u8> {
        let data = new List<u8> {};
        data.add(u8(255));
        return data;
      }
      run() {
        let data = this.bytes();
        console.log(data[0] + u8(1));
        data[0] = u8(128);
        let item = data.at(0);
        if (item == null) { return 1.0; } console.log(item);
        let last = data.pop();
        console.log(last);
        let m = new Map<string, u64> { ("x", u64(-1)) };
        console.log(m["x"]);
        m.set("x", u64(7));
        let v = m.get("x");
        if (v == null) { return 1.0; } console.log(v);
        let floats = new List<f32> {};
        floats.add(f32(1.5));
        console.log(floats[0] + f32(1.0));
        return 0.0;
      }
    }""", "0\n128\n128\n18446744073709551615\n7\n2.5\n")
    for expr in ["u8(1) << by", "u32(1) >> -by", "i32(1) / i32(by - 256)",
                 "-9223372036854775808 % (by - 257)"]:
        expect_numeric_trap(expr)
    reject("""class App {
      value(v: int): int { return v; }
      value(v: i64): i64 { return v; }
      run() { return 0.0; }
    }""", "重複")
    for expr, reason in [
        ("18446744073709551616", "u64"), ("0x", "整数リテラル"),
        ("u8(1) << 8", "シフト幅"), ("1 >> -1", "シフト幅"),
        ("u32(1) + i32(1)", "同型"), ("~1.0", "整数型"),
        ("f32(1) & f32(2)", "演算子"), ('u8("x")', "数値型"),
    ]:
        reject("class App { run() { let x = " + expr + "; return 0.0; } }", reason)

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
