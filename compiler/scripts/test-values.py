"""Run generated LLVM under ASan and count allocations, including on throw."""
import sys
from pathlib import Path
from shutil import copytree
from subprocess import run
from tempfile import TemporaryDirectory

suite = sys.argv[1]
clang = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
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
        for opt in (["-O0", "-O2"] if suite in ("arrays", "generic-methods", "enums", "strings") else ["-O0"]):
            run([*clang, opt, "-fsanitize=address", "-Wno-override-module", "-include", "scripts/track-alloc.h",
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
    run([*clang, "-O2", "-Wno-override-module", ir, *runtime, "-o", exe], check=True)
    result = run([exe], capture_output=True)
    assert result.returncode == 86, (expr, result)


if suite == "compiler-mini":
    copytree("examples/compiler-mini", root, dirs_exist_ok=True)
    put("row.nx", "struct Row { id: int; }")
    app = main.read_text()
    ir = execute("""import { Row } from './row.nx';
    class App {
      run() {
        let rows = new List<Row> {};
        for (let i = 0; i < 64; i = i + 1) { rows.add(new Row { id: i }); }
        rows.add(rows[1]);
        rows[0] = new Row { id: 99 };
        if (rows.remove(new Row { id: 3 }) == false) { return 1.0; }
        let last = rows.pop();
        console.log(rows[0].id);
        console.log(rows[3].id);
        console.log(last.id);
        return 0.0;
      }
    }""", "99\n4\n1\n")
    assert "call i32 @naxus_list_value_push" in ir
    execute(app, "x = 1 + 2\n")
    for expr, output, code in [
        ("let foo7=12+34;", "foo7 = 12 + 34\n", 0),
        ("let x = 1 + ;", "syntax error at\n12\n", 1),
        ("let x = 1 ? 2;", "syntax error at\n10\n", 1),
    ]:
        execute(app.replace("let x = 1 + 2;", expr), output, code)

elif suite == "generic-methods":
    def definitions(ir, symbol):
        return sum(line.startswith("define ") and "@" + symbol + ".generic." in line
                   for line in ir.splitlines())

    ir = execute(Path("examples/generic-methods/main.nx").read_text(), "42\n-1\n20\n")
    assert definitions(ir, "App_firstOr") == 2

    put("box.nx", "struct Box<T> { value: T; }")
    put("helper.nx", """class Helper {
      echo<T>(x: T): T { let copy: T = x; return copy; }
      unused<T>(a: T): T { return a + a; }
      number(): int { return this.echo<i64>(7); }
    }""")
    source = """import { Helper } from './helper.nx';
    import { Box } from './box.nx';
    class App {
      constructor(private helper: Helper) {}
      noisy(): int { console.log(8); return 9; }
      wrap<T>(x: T): Box<T> { return new Box<T> { value: this.helper.echo<T>(x) }; }
      first<T>(items: List<Box<T>>): T { return items[0].value; }
      lookup<T>(items: Map<string, T>): T { return items["key"]; }
      head<T>(a: Array<T, 2>): T { return a[0]; }
      repeat<T>(x: T, n: int): T {
        if (n == 0) { return x; }
        return this.repeat(x, n - 1);
      }
      clone<T>(items: List<T>): List<T> {
        let result = new List<T> {};
        for (let i = 0; i < items.length(); i = i + 1) { result.add(items[i]); }
        return result;
      }
      run() {
        console.log(this.helper.number());
        console.log(this.helper.echo(this.noisy()));
        console.log(this.helper.echo(u64(10)));
        let xs = new List<Box<int>> {};
        xs.add(this.wrap(11));
        let ys = this.clone(xs);
        console.log(this.first(ys));
        let nested = new Box { value: new Box { value: 12 } };
        console.log(nested.value.value);
        let pair = new Box<Array<u8, 2>> { value: [u8(13), u8(1)] };
        let triple = new Box { value: [u8(14), u8(2), u8(3)] };
        console.log(this.head(pair.value));
        console.log(triple.value[0]);
        let map = new Map<string, string> { ("key", "test") };
        console.log(this.repeat(this.lookup(map), 2));
        return 0.0;
      }
    }"""
    ir = execute(source, "7\n8\n9\n10\n11\n12\n13\n14\ntest\n")
    assert definitions(ir, "Helper_echo") == 2
    assert definitions(ir, "Helper_unused") == 0
    assert definitions(ir, "App_repeat") == 1

    for name in ("article", "article-row"):
        put(name + ".nx", Path("examples/cqrs-strict", name + ".nx").read_text())
    put("database-error.nx", Path("packages/@naxus/cqrs/pg/database-error.nx").read_text())
    repository = Path("examples/cqrs-strict/article-query-repository.nx").read_text()
    decoder = repository[repository.index("  decodeRows<"):repository.index("  firstId(")]
    app = """import { Article } from './article.nx';
    import { ArticleRow } from './article-row.nx';
    import { DatabaseError } from './database-error.nx';
    class App {
    """ + decoder + """
      run() {
        let ids = new List<ArticleRow> {};
        ids.add(new ArticleRow { id: 27 });
        let rows = this.decodeRows<ArticleRow>(Json.encode(ids), "ids");
        console.log(rows[0].id);
        let articles = this.decodeRows<Article>("[]", "list");
        console.log(articles.length());
        return 0.0;
      }
    }"""
    ir = execute(app, "27\n0\n")
    assert definitions(ir, "App_decodeRows") == 2
    put("decode-errors.nx", """import { Interceptor } from '@naxus/di/interceptor';
    import { DatabaseError } from './database-error.nx';
    @Interceptor()
    class DecodeErrors {
      error(e: DatabaseError): double { console.log(e.operation); return 1.0; }
    }""")
    invalid = app.replace("class App {", """import { UseInterceptor } from '@naxus/di/use-interceptor';
    import { DecodeErrors } from './decode-errors.nx';
    class App {
      constructor(private errors: DecodeErrors) {}""")
    invalid = invalid.replace("run() {", "@UseInterceptor(DecodeErrors) run() {")
    execute(invalid.replace('("[]", "list")', '("[", "list")'), "27\nlist\n", 1)

    # The production parser reads just the kind. Here we exercise returning
    # a whole owned Token from a borrowed list, including cleanup on throw.
    copytree("examples/compiler-mini", root, dirs_exist_ok=True)
    parser = (root / "parser.nx").read_text()
    parser = parser[:parser.index("  expect(")] + """
      checkedAt<T>(items: List<T>, index: int): T {
        if (index >= items.length()) { throw new SyntaxError { offset: u64(index) }; }
        return items[index];
      }
      expect(tokens: List<Token>, index: int, kind: TokenKind): void {
        let token = this.checkedAt(tokens, index);
        if (token.kind != kind) { throw new SyntaxError { offset: token.offset }; }
      }
    """ + parser[parser.index("  parse("):]
    put("parser.nx", parser)
    app = main.read_text()
    ir = execute(app, "x = 1 + 2\n")
    assert definitions(ir, "Parser_checkedAt") == 1
    execute(app.replace("let x = 1 + 2;", "let x = 1 + ;"), "syntax error at\n12\n", 1)
    execute(app.replace('this.lexer.tokenize("let x = 1 + 2;")', "new List<Token> {}")
            .replace("class App", "import { Token } from './token.nx';\nclass App"),
            "syntax error at\n0\n", 1)

    reject("""class App {
      same<T>(x: T, y: T): T { return x; }
      run() {
        let result = this.same(u8(1), 2);
        return 0.0;
      }
    }""", "main.nx:4:27 !> 型パラメータ T が一致しません")

elif suite == "enums":
    copytree("examples/enums", root, dirs_exist_ok=True)
    ir = execute(main.read_text(), "all\ntitle=\ntitle=Naxus\n")
    assert "switch i64" in ir
    put("kind.nx", "enum Kind { Begin; End; }")
    put("box.nx", "struct Box<T> { value: T; }")
    put("record.nx", "struct Record { id: int; name: string; tags: List<string>; }")
    put("item.nx", """import { Record } from './record.nx';
        import { Box } from './box.nx';
        enum Item { Empty; Text(string); Row(Record); Number(Box<int>); Amount(decimal); Flag(boolean); Small(u8); }""")
    put("packet.nx", """import { Item } from './item.nx';
        struct Packet { ok: boolean; bytes: Array<u32, 3>; item: Item; }""")
    put("message.nx", """import { Packet } from './packet.nx';
        enum Message { Send(Packet); Skip; }""")
    put("entry.nx", """import { Item } from './item.nx';
        import { Kind } from './kind.nx';
        struct Entry { kind: Kind; item: Item; tail: string; }""")
    imports = """import { Kind } from './kind.nx';
    import { Box } from './box.nx';
    import { Item } from './item.nx';
    import { Entry } from './entry.nx';
    import { Packet } from './packet.nx';
    import { Message } from './message.nx';
    import { Record } from './record.nx';
    """
    app = imports + """class App {
      marker(): Kind { console.log("once"); return Kind.Begin; }
      pass<T>(k: T): T { return k; }
      decode<T>(k: Kind, text: string): List<T> {
        match (k) {
          .Begin => { return Json.decode<List<T>>(text); }
          .End => { return new List<T> {}; }
        }
      }
      read<T>(item: T): string {
        match (item) {
          .Row(row) => { return row.name + row.tags[0]; }
          .Text(text) => { return text; }
          .Number(box) => { console.log(box.value); return "number"; }
          .Amount(amount) => { console.log(amount); return "decimal"; }
          .Flag(flag) => { if (flag) { return "yes"; } return "no"; }
          .Small(byte) => { console.log(byte); return "byte"; }
          .Empty => { return "empty"; }
        }
      }
      make(): Item {
        return Item.Row(new Record { id: 1, name: "n" + "x", tags: this.tags() });
      }
      tags(): List<string> { let tags = new List<string> {}; tags.add("!"); return tags; }
      run() {
        let box = new Box { value: this.pass(Kind.End) };
        match (this.marker()) {
          .Begin => {
            match (box.value) {
              .End => {
                let items = this.decode<Record>(Kind.Begin, "[]");
                if (items.length() != 0) { return 1.0; }
                console.log("begin");
              }
              .Begin => { return 1.0; }
            }
          }
          .End => { return 1.0; }
        }
        let packet = new Packet { ok: true, bytes: [u32(7), u32(8), u32(9)], item: this.make() };
        match (Message.Send(packet)) {
          .Send(p) => {
            if (p.bytes[2] != u32(9)) { return 1.0; }
            console.log(this.read(p.item));
          }
          .Skip => { return 1.0; }
        }
        console.log(this.read(packet.item));
        let rows = new List<Entry> {};
        for (let i = 0; i < 10; i = i + 1) {
          let entry = new Entry { kind: Kind.Begin, item: this.make(), tail: "last" };
          rows.add(entry);
        }
        let saved = rows[0].item;
        rows[0] = new Entry { kind: Kind.End, item: Item.Text("a" + "b"), tail: "t" };
        if (rows[0].kind != Kind.End) { return 1.0; }
        console.log(this.read(saved));
        console.log(this.read(saved));
        console.log(this.read(rows[0].item));
        console.log(this.read(Item.Empty));
        console.log(this.read(Item.Number(new Box { value: 27 })));
        console.log(this.read(Item.Amount(1.20m + 0.1m)));
        console.log(this.read(Item.Flag(true)));
        console.log(this.read(Item.Small(u8(42))));
        return 0.0;
      }
    }"""
    ir = execute(app, "once\nbegin\nnx!\nnx!\nnx!\nnx!\nab\nempty\n27\nnumber\n1.3\ndecimal\nyes\n42\nbyte\n")
    assert "@naxus_json_decode_list_Record(" in ir
    assert ir.count("call i64 @App_marker(") == 1
    put("failure.nx", "struct Failure { reason: string; }")
    put("errors.nx", """import { Interceptor } from '@naxus/di/interceptor';
    import { Failure } from './failure.nx';
    @Interceptor() class Errors {
      error(e: Failure): double { console.log(e.reason); return 1.0; }
    }""")
    app = """import { ArticleFilter } from './article-filter.nx';
    import { UseInterceptor } from '@naxus/di/use-interceptor';
    import { Failure } from './failure.nx';
    import { Errors } from './errors.nx';
    class App {
      constructor(private errors: Errors) {}
      fail(): string { throw new Failure { reason: "init" }; }
      @UseInterceptor(Errors)
      run() {
        match (ArticleFilter.Title("nx" + "!")) {
          .All => { return 2.0; }
          .Title(s) => { throw new Failure { reason: s }; }
        }
      }
    }"""
    execute(app, "nx!\n", 1)
    execute(app.replace('"nx" + "!"', "this.fail()"), "init\n", 1)

elif suite == "arrays":
    ir = execute(Path("examples/arrays/main.nx").read_text(), "7\n8\n")
    assert "alloca [6 x i8]" in ir and "{ ptr, i64 } %bytes" in ir
    assert "call void @llvm.memcpy" not in ir
    pack = ir.split("define ptr @App_pack(", 1)[1].split("\n}", 1)[0]
    assert "ptr %nx.out" in pack and "alloca [6 x i8]" not in pack
    put("frame.nx", "struct Frame { prefix: u8; bytes: Array<u8, 3>; label: string; }")
    ir = execute("""import { Frame } from './frame.nx';
    class App {
      copy(a: Array<u8, 3>): Array<u8, 3> { return a; }
      make() { let bytes = [u8(1), u8(2), u8(3)]; return bytes; }
      read(s: Slice<u8>): u8 { return s[0]; }
      first(a: Array<u8, 3>, popped: Frame): u8 { return a[0]; }
      run() {
        let a = this.make();
        let b = a;
        let c = this.copy(a);
        let frame = new Frame { prefix: u8(4), bytes: a, label: "frame" };
        a[0] = u8(9);
        console.log(a[0]);
        console.log(b[0]);
        console.log(c[0]);
        console.log(frame.bytes[0]);
        console.log(frame.label);
        let saved = frame.bytes;
        saved[0] = u8(7);
        console.log(this.read(frame.bytes.slice(0, 1)));
        let frames = new List<Frame> {};
        frames.add(frame);
        console.log(frames[0].bytes[2]);
        if (this.first(frames[0].bytes, frames.pop()) != u8(1)) { return 5.0; }
        let max = new Array<u8, 65536> {};
        max[65535] = u8(255);
        if (max[65535] != u8(255)) { return 3.0; }
        let zero = new Array<u8, 256> {};
        console.log(zero[255]);
        let empty = new Array<int, 0> {};
        console.log(empty.slice(0, 0).length());
        {
          let v = a.slice(0, a.length());
          let alias = v;
          let sub = alias.slice(1, 3);
          console.log(sub[1]);
          console.log(sub.slice(2, 2).length());
        }
        a[1] = u8(8);
        console.log(this.read(a.slice(1, 2)));
        let flags = [false, true];
        for (let k=0; k<2; k=k+1) {
          let selected = flags[k] ? b.slice(0,1) : c.slice(0,1);
          if (selected[0] != u8(1)) { return 4.0; }
        }
        b[0] = u8(2);
        c[0] = u8(3);
        if (flags[0]) { return 2.0; }
        let floats = [f32(0.5), f32(1.25)];
        if (flags[1]) { console.log(floats[1]); }
        return 0.0;
      }
    }""", "9\n1\n1\n1\nframe\n1\n3\n0\n0\n3\n0\n8\n1.25\n")
    assert "[3 x i8]" in ir and "call void @llvm.memcpy" in ir
    put("errors.nx", """import { Interceptor } from '@naxus/di/interceptor';
    import { BoundsError } from '@naxus/collections/bounds-error';
    @Interceptor()
    class Errors {
      error(e: BoundsError): double { console.log(e.code); return 9.0; }
    }""")
    put("partial.nx", "struct Partial { name: string; tags: List<int>; last: int; }")
    for expr, code in [
        ("a[i]", 1), ("a[9223372036854775807 - i + 1]", 1),
        ("a.slice(0, 1)[i]", 1), ("a.slice(-i, 1).length()", 2),
        ("a.slice(i, 0).length()", 2), ("a.slice(1, i + 1).length()", 2),
        ("this.write(-i)", 1),
    ]:
        execute("""import { UseInterceptor } from '@naxus/di/use-interceptor';
        import { Errors } from './errors.nx';
        import { Partial } from './partial.nx';
        class App {
          constructor(private errors: Errors) {}
          write(i: int): int { let a = [1]; a[i] = 5; return 6; }
          fail(i: int): int {
            let a = [42];
            let p = new Partial { name: "start", tags: new List<int> {}, last: EXPR };
            return p.last;
          }
          @UseInterceptor(Errors)
          run() { console.log(this.fail(1)); return 0.0; }
        }""".replace("EXPR", expr), f"{code}\n", 9)
    for stmt, reason in [
        ("let b: Array<int, 3> = a;", "一致しません"),
        ("let b = [1, false];", "同じ型"),
        ("let b = a[2];", "範囲外"),
        ("let s = a.slice(0, 2); a[0] = 5; console.log(s[0]);", "借用中"),
    ]:
        reject("class App { run() { let a = [1, 2]; " + stmt + " return 0.0; } }", reason)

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
    for opt in ("-O0", "-O2"):
        probe = root / "test-utf8"
        run([*clang, opt, "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
             "scripts/test-utf8.c", "-o", probe], check=True)
        run([probe], check=True)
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

    execute(Path("examples/strings/main.nx").read_text(), "26085\n4\n-1\n日𐐀\n")
    put("part.nx", "struct Part { text: string; }")
    put("word.nx", "enum Word { Found(string); Missing; }")
    execute("""import { Part } from './part.nx';
    import { Word } from './word.nx';
    class App {
      get(s: string): string { return s.substring(1, s.length()); }
      marker(n: int): int { console.log(n); return n; }
      contains(s: string): boolean { return s.contains("日"); }
      scan(s: string): void {
        for (let i = 0; i <= s.length(); i = i + 1) {
          let off = s.byteOffset(i);
          console.log(off);
          console.log(s.scalarIndex(off));
          console.log(s.codePointAt(i));
        }
        console.log(s.scalarIndex(2));
        console.log(s.byteOffset(0 - 1));
        console.log(s.codePointAt(0 - 1));
        console.log(s.scalarIndex(s.byteLength() + 1));
        console.log(s.byteOffset(s.length() + 1));
        console.log(s.substring(0, 0));
        console.log(s.substring(s.length(), s.length()));
      }
      run() {
        this.scan("Aé日𐐀");
        let part = new Part { text: this.get("A日𐐀") };
        let list = new List<string> {};
        list.add(part.text.substring(this.marker(0), this.marker(1)));
        let found = Word.Found((list[0] + "𐐀").substring(0, 2));
        match (found) {
          .Missing => { return 1.0; }
          .Found(t) => { console.log(t.substring(1, 2)); console.log(t); }
        }
        console.log(this.get(part.text).codePointAt(0));
        if (this.contains(list[0]) == false) { return 2.0; }
        if ("".contains("") == false) { return 3.0; }
        if ("日".startsWith("") == false) { return 4.0; }
        if ("".endsWith("") == false) { return 5.0; }
        if ("abc".startsWith("abcd")) { return 6.0; }
        if ("日a".endsWith("日")) { return 7.0; }
        if ("a".contains("A")) { return 8.0; }
        console.log("é".indexOf("é"));
        console.log("é".indexOf("́"));
        console.log("あaaab".indexOf("aab"));
        console.log("a".indexOf(""));
        console.log("".indexOf("abc"));
        console.log("A日𐐀".substring(1, 3).indexOf("𐐀"));
        return 0.0;
      }
    }""", "0\n0\n65\n1\n1\n233\n3\n2\n26085\n6\n3\n66560\n10\n4\n-1\n"
          "-1\n-1\n-1\n-1\n-1\n\n\n0\n1\n𐐀\n日𐐀\n66560\n-1\n1\n2\n0\n-1\n1\n")
    put("errors.nx", """import { Interceptor } from '@naxus/di/interceptor';
        import { BoundsError } from '@naxus/collections/bounds-error';
        @Interceptor() class Errors {
          error(e: BoundsError): double { console.log(e.code); return 7.0; }
        }""")
    put("pair.nx", "struct Pair { first: string; second: string; }")
    app = """import { UseInterceptor } from '@naxus/di/use-interceptor';
    import { Pair } from './pair.nx';
    import { Errors } from './errors.nx';
    class App {
      constructor(private errors: Errors) {}
      cut(start: int, end: int): Pair {
        return new Pair { first: "A日".substring(1, 2), second: ("A" + "日").substring(start, end) };
      }
      @UseInterceptor(Errors)
      run() {
        let pair = this.cut(START, END);
        console.log(pair.second);
        return 0.0;
      }
    }"""
    for start, end in [("0 - 1", "1"), ("2", "1"), ("1", "3")]:
        execute(app.replace("START", start).replace("END", end), "2\n", 7)
    for expr, reason in [
        ('"日".substring(0, 2)', "範囲外"),
        ('"ab".substring(1, 0)', "開始位置"),
        ('"abc".substring(0 - 1, 0)', "範囲外"),
        ('"abc".codePointAt("x")', "int"),
        ('"abc".contains(0)', "string"),
    ]:
        reject("class App { run() { let x = " + expr + "; return 0.0; } }", reason)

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
