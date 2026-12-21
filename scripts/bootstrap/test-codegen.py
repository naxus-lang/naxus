"""Execute Naxus-generated IR independently of the Stage 0 driver."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
STAGE0 = ROOT / "target/debug/naxus"
PROJECT = ROOT / "naxus-compiler"


def run(*args, status=0):
    p = subprocess.run(args, text=True, capture_output=True, timeout=30)
    assert p.returncode == status, (args, p.returncode, p.stdout, p.stderr)
    return p.stdout


def execute(binary, entry, tmp, name, status, stdout, *runtime):
    ir = tmp / (name + ".ll")
    run(STAGE0, "check", entry)
    run(binary, "check", entry, ROOT / "packages")
    run(binary, "compile", entry, ROOT / "packages", ir)
    run("llvm-as", ir, "-o", "/dev/null")
    for level in ("-O0", "-O2"):
        exe = tmp / (name + level)
        run("clang", "-Wno-override-module", level, ir, *runtime, "-o", exe)
        assert run(exe, status=status) == stdout
    return ir.read_text()


def check_loop_lowering(binary, tmp):
    rt = ROOT / "runtime/naxus_rt.c"
    main = tmp / "main.nx"
    source = """class App { run() {
      let text = "ab日cd";
      let count = 0;
      for (let i = 0; i < 5; i = i + 1) {
        if (text.startsWith("ab")) { count = count + 1; }
        if (text.endsWith("cd")) { count = count + 2; }
        if (text.contains("日")) { count = count + text.indexOf("日"); }
      }
      console.log(count);
      return 0.0;
    } }"""
    main.write_text(source)
    ir = execute(binary, main, tmp, "constant-query", 0, "25\n", rt)
    assert ir.rindex("call i64 @naxus_string_index_of") < ir.index("br label %test")
    main.write_text(source.replace("count + 2;", 'count + 2; text = "z";'))
    ir = execute(binary, main, tmp, "changed-query", 0, "3\n", rt)
    assert ir.index("call i64 @naxus_string_starts_with") > ir.index("br label %test")

    (tmp / "entry.nx").write_text("struct Entry { key: int; value: int; }")
    main.write_text("""import { Entry } from './entry.nx';
    class App { run() {
      let xs = new List<Entry> {};
      for (let i = 0; i < 300; i = i + 1) {
        xs.add(new Entry { key: i, value: i * 2 });
      }
      xs[10] = xs[299];
      console.log(xs[10].value + xs[200].key + xs.length());
      return 0.0;
    } }""")
    for layout, flags in (("packed-record", []), ("boxed-record", ["-DNAXUS_BOXED_ROWS"])):
        execute(binary, main, tmp, layout, 0, "1098\n", rt, ROOT / "runtime/naxus_list.c", *flags)

    main.write_text("""class App { run() {
      let word = "日abc";
      let result = "empty";
      for (let i = 0; i < 33; i = i + 1) {
        let prefix = word.substring(0, 1 + i % 3);
        result = prefix.substring(0, prefix.length());
      }
      console.log(result);
      return 0.0;
    } }""")
    execute(binary, main, tmp, "text-owners", 0, "日ab\n", rt)

    # Hints belong to distinct back edges. Neither vectorization nor
    # unrolling may lose the tail of a non-multiple trip count.
    source = """class App {
      amount(x: int): int { return x * 7; }
      run() {
        let total = 0;
        for (let i = 0; i < 1031; i = i + 1) {
          total = total + this.amount(i % 31);
        }
        let history = new Array<int, 8> {};
        for (let j = 0; j < 1003; j = j + 1) {
          let k = j % 8;
          total = total + history[k];
          history[k] = j;
        }
        for (let n = 0; n < 1025; n = n + 1) {
          let bits = u32(n * 33);
          total = total + int(bits & u32(255));
        }
        console.log(total);
        return 0.0;
      }
    }"""
    def answer(limit):
        total = sum((i % 31) * 7 for i in range(limit))
        total += sum(range(1003 - 8)) + sum((n * 33) & 255 for n in range(1025))
        return f"{total}\n"

    main.write_text(source)
    ir = execute(binary, main, tmp, "loop-hints", 0, answer(1031), rt)
    assert ir.count('!"llvm.loop.vectorize.width"') == 2
    assert ir.count('!"llvm.loop.unroll.count"') == 1
    assert ir.count(", !llvm.loop !") == 3
    main.write_text(source.replace("1031", "17"))
    ir = execute(binary, main, tmp, "short-loop", 0, answer(17), rt)
    assert ir.count('!"llvm.loop.vectorize.width"') == 1
    main.write_text(source.replace("return x * 7;", "console.log(x); return x * 7;"))
    expected = "".join(f"{i % 31}\n" for i in range(1031)) + answer(1031)
    ir = execute(binary, main, tmp, "logging-loop", 0, expected, rt)
    assert ir.count('!"llvm.loop.vectorize.width"') == 1

    entry = ROOT / "examples/di-scopes/main.nx"
    ir = execute(binary, entry, tmp, "shared-state", 0, "0\n11\n22\n7\n22\n8\n8\n", rt)
    assert "define i32 @main() norecurse" in ir
    assert "store double 0.0, ptr @state" in ir


def check_async_lowering(binary, tmp):
    runtime = ROOT / "runtime"
    rt = runtime / "naxus_rt.c"
    tasks = (rt, runtime / "naxus_list.c", runtime / "naxus_tasks.c", runtime / "naxus_switch.S")
    main = tmp / "main.nx"
    source = (ROOT / "examples/async-state/main.nx").read_text()
    ir = execute(binary, ROOT / "examples/async-state/main.nx", tmp, "projection", 0, "6\n2\n4\n", *tasks)
    assert "call ptr @nx_tasks_new" not in ir
    main.write_text(source.replace("inputs.add(3);", "").replace("inputs.add(1);", "").replace("inputs.add(2);", ""))
    ir = execute(binary, main, tmp, "empty", 0, "", *tasks)
    assert "call ptr @nx_tasks_new" not in ir
    # Observable effects must still be interleaved by the scheduler.
    main.write_text(source.replace("await Task.yield();", "console.log(n); await Task.yield();"))
    ir = execute(binary, main, tmp, "interleave", 0, "3\n1\n2\n3\n2\n3\n6\n2\n4\n", *tasks)
    assert "call i64 @nx_tasks_add" in ir
    main.write_text(source.replace("Task.yield()", "Task.sleep(0)"))
    ir = execute(binary, main, tmp, "delayed", 0, "6\n2\n4\n", *tasks)
    assert "call i64 @nx_tasks_add" in ir

    # Closed sources ignore later events. Alias identity and the per-sink
    # take counter survive independent notifications on a second subject.
    events = """class App { run() {
      let a = new Subject<int>();
      let b = new Subject<int>();
      let alias: Observable<int> = a;
      let ticket = alias.subscribe(x => console.log(x));
      b.subscribe(x => console.log(x + 100));
      a.map(x => x * 10).take(1).subscribe(x => console.log(x));
      a.next(1);
      b.next(2);
      a.next(3);
      ticket.unsubscribe();
      a.next(4);
      b.complete();
      b.next(5);
      a.complete();
      return 0.0;
    } }"""
    main.write_text(events)
    ir = execute(binary, main, tmp, "subjects", 0, "1\n10\n102\n3\n", rt)
    assert "call i1 @deliver" in ir and "@nx_observe" not in ir
    main.write_text(events.replace("a.next(1);", "for (let i = 1; i < 2; i = i + 1) { a.next(i); }"))
    ir = execute(binary, main, tmp, "dispatch", 0, "1\n10\n102\n3\n", *tasks,
                 runtime / "naxus_reactive.c", runtime / "naxus_observers.c")
    assert "call ptr @nx_observe" in ir

    # Check order, not just an aggregate. Force the same pipeline through
    # the runtime as an oracle by making one input nonliteral.
    rx = (*tasks, runtime / "naxus_reactive.c", runtime / "naxus_observers.c")
    window = (ROOT / "examples/reactive-window/main.nx").read_text()
    window = window.replace("x => this.record(x)", "x => console.log(x + 100)")
    for label, body in [("fixed", window), ("dynamic", window.replace("nextAsync(5)", "nextAsync(2 + 3)"))]:
        main.write_text(body)
        ir = execute(binary, main, tmp, label, 0, "110\n20\n120\n150\n0\n", *rx)
        assert ("call ptr @nx_observe" in ir) == (label == "dynamic")
    # concatMap delivers inline, including when mergeMap also admits
    # a new event and releases a previously suspended job on that send.
    mixed = window.replace("ids.switchMap", "ids.concatMap")
    mixed = (mixed[:mixed.index("    await ids.nextAsync")]
             + "".join(f"    await ids.nextAsync({x});\n" for x in (6, 1, 1, 3, 8))
             + mixed[mixed.index("    ids.complete()"):])
    expected = "60\n10\n110\n10\n110\n30\n130\n80\n160\n180\n0\n"
    for label, body in [("inline", mixed), ("runtime", mixed.replace("nextAsync(6)", "nextAsync(3 + 3)"))]:
        main.write_text(body)
        ir = execute(binary, main, tmp, "mixed-" + label, 0, expected, *rx)
        assert ("call ptr @nx_observe" in ir) == (label == "runtime")
    main.write_text(window.replace("await Task.yield();", "await Task.sleep(0);"))
    ir = execute(binary, main, tmp, "rx-timer", 0, "110\n20\n120\n150\n0\n", *rx)
    assert "call ptr @nx_observe" in ir

    stream = (ROOT / "examples/reactive-async/main.nx").read_text()
    main.write_text(stream.replace("yield 5;", "yield 5; yield 6;"))
    ir = execute(binary, main, tmp, "forward", 0, "8\n10\n12\n", *rx)
    assert "call ptr @nx_tasks_new" not in ir and "call ptr @nx_observe" not in ir
    main.write_text(stream.replace("yield 5;", "console.log(77); yield 5;"))
    ir = execute(binary, main, tmp, "stream-effects", 0, "8\n77\n10\n", *rx)
    assert "call ptr @nx_tasks_new" in ir
    main.write_text(stream.replace("return x * 2;", "console.log(x); return x * 2;"))
    ir = execute(binary, main, tmp, "mapper-effects", 0, "4\n8\n5\n10\n", *rx)
    assert "call ptr @nx_observe" in ir

    entry = ROOT / "examples/reactive-di/main.nx"
    ir = execute(binary, entry, tmp, "scoped", 0, "1\n2\n20\n3\n30\n30\n4\n40\n5\n", rt)
    assert "@bindings" in ir


def check_app_lowering(binary, tmp):
    main = tmp / "main.nx"
    runtime = ROOT / "runtime"
    rt = runtime / "naxus_rt.c"
    tasks = (rt, runtime / "naxus_tasks.c", runtime / "naxus_switch.S")
    # Unequal numbers of suspensions, including two consecutive yields.
    source = """class App {
      async first(x: int): Future<int> {
        console.log(x);
        await Task.yield();
        let y = x * 3;
        console.log(y);
        await Task.yield();
        await Task.yield();
        console.log(y + 1);
        return y;
      }
      async second(x: int): Future<int> {
        console.log(x);
        await Task.yield();
        console.log(x + 1);
        return x - 1;
      }
      async run() {
        let [a, b] = await Task.all([this.first(3), this.second(5)]);
        console.log(a - b);
        return 0.0;
      }
    }"""
    expected = "3\n5\n9\n6\n10\n5\n"
    main.write_text(source)
    ir = execute(binary, main, tmp, "rounds", 0, expected, *tasks)
    assert "call ptr @nx_tasks_new" not in ir
    arguments = source.replace("class App {", """
    class App {
      argument(x: int): int { console.log(x + 100); return x; }
    """).replace("first(3)", "first(this.argument(3))").replace("second(5)", "second(this.argument(5))")
    main.write_text(arguments)
    ir = execute(binary, main, tmp, "arguments", 0, "103\n105\n" + expected, *tasks)
    assert "call ptr @nx_tasks_new" not in ir
    race = source.replace("let [a, b] = await Task.all", "let winner = await Task.race")
    main.write_text(race.replace("console.log(a - b)", "console.log(winner)"))
    ir = execute(binary, main, tmp, "race", 0, "3\n5\n9\n6\n4\n", *tasks)
    assert "call i64 @nx_tasks_wait" in ir
    for name, change in (("timer", "Task.sleep(0)"), ("division", "Task.yield()")):
        variant = source.replace("Task.yield()", change, 1)
        if name == "division":
            variant = variant.replace("x * 3", "27 / x")
        main.write_text(variant)
        ir = execute(binary, main, tmp, name, 0, expected, *tasks)
        assert ir.count("call i64 @nx_tasks_add") == 2

    main.write_text("""class App { run() {
      let rates = new Map<string, int> {};
      rates.set("k", 7);
      let total = 0;
      for (let i = 0; i < 5; i = i + 1) { total = total + rates["k"]; }
      for (let j = 0; j < 4; j = j + 1) {
        rates.set("k", j);
        total = total + rates["k"];
      }
      console.log(total);
      return 0.0;
    } }""")
    ir = execute(binary, main, tmp, "lookup", 0, "41\n", rt, runtime / "naxus_map.c")
    assert ir.index("call i64 @naxus_map_get_int") < ir.index("br label %test")
    assert ir.rindex("call i64 @naxus_map_get_int") > ir.rindex("call double @naxus_map_set_int")

    main.write_text("""class App { run() {
      let xs = new List<int> {};
      for (let i = 0; i < 257; i = i + 1) { xs.add(i); }
      xs[1] = xs[256];
      console.log(xs[1] + xs.length());
      return 0.0;
    } }""")
    for layout, mode in (("growth", []), ("boxed", ["-DNAXUS_BOXED_ROWS"])):
        execute(binary, main, tmp, layout, 0, "513\n", rt, runtime / "naxus_list.c", *mode)

    ir = execute(binary, ROOT / "examples/parallel/main.nx", tmp, "batches", 0,
                 "167167000\n500\n3\n", rt, runtime / "naxus_list.c", runtime / "naxus_threads.c")
    assert ir.count("call ptr @naxus_threads_pool(") == 2
    assert "call ptr @naxus_threads_pool(i64 4)" in ir

    main.write_text("""class App { run() {
      console.log(0.000m);
      console.log(120.0300m);
      return 0.0;
    } }""")
    ir = execute(binary, main, tmp, "canonical", 0, "0\n120.03\n", rt)
    assert "call ptr @naxus_decimal_parse" not in ir


def check_value_lowering(binary, tmp):
    runtime = ROOT / "runtime"
    rt = runtime / "naxus_rt.c"
    main = tmp / "main.nx"
    scope = ROOT / "examples/di-scopes"
    for src in scope.glob("*.nx"):
        if src.name != "main.nx":
            (tmp / src.name).write_text(src.read_text())
    app = (scope / "main.nx").read_text()
    start = app[:app.index("    this.config.publish")]
    body = """    let total = 0.0;
    this.config.publish(7.0);
    for (let i = 0; i < 1025; i = i + 1) {
      this.appScope.withScope<HttpRequestScope>(outer => {
        outer.resolve<RequestHandler>().write(double(i % 7));
        this.appScope.withScope<HttpRequestScope>(inner => {
          total = total + inner.resolve<CacheReader>().read();
          inner.resolve<RequestHandler>().write(3.0);
          total = total + inner.resolve<CacheReader>().read();
        });
        total = total + outer.resolve<CacheReader>().read();
        total = total + outer.resolve<RequestHandler>().configRevision();
      });
    }
    console.log(total);
    return 0.0;
  }
}"""
    expected = sum(10 + i % 7 for i in range(1025))
    main.write_text(start + body)
    ir = execute(binary, main, tmp, "exact", 0, f"{expected}\n", rt)
    assert ir.count("fadd reassoc double") == 4
    assert ir.count("alloca [1 x i64]") == 2
    main.write_text(start + body.replace("publish(7.0)", "publish(7.5)"))
    ir = execute(binary, main, tmp, "fraction", 0, f"{expected + 512.5}\n", rt)
    assert "reassoc" not in ir
    main.write_text(start + body.replace("let total = 0.0;", "let total = 1.0;"))
    ir = execute(binary, main, tmp, "initial", 0, f"{expected + 1}\n", rt)
    assert "reassoc" not in ir

    feedback = body.replace("7.0", "0.0").replace("write(3.0)", "write(total)")
    main.write_text(start + feedback.replace("double(i % 7)", "double(i % 1)"))
    ir = execute(binary, main, tmp, "feedback", 0, "0\n", rt)
    assert "reassoc" not in ir

    cache = tmp / "request-cache.nx"
    cache.write_text(cache.read_text()
                     .replace("private value: double;", "private extra: double; private value: double;")
                     .replace("this.value = value;", "this.value = value; this.extra = 2.0;")
                     .replace("return this.value;", "return this.value + this.extra;"))
    main.write_text(start + body)
    ir = execute(binary, main, tmp, "scope-fields", 0, f"{expected + 4 * 1025}\n", rt)
    assert ir.count("alloca [2 x i64]") == 2 and "reassoc" not in ir

    (tmp / "entry.nx").write_text("struct Entry { name: string; n: int; }")
    source = """import { Entry } from './entry.nx';
class App { run() {
  let rows = Json.decode<List<Entry>>(' [ { "name": "日", "n": -7 }, {"name":"","n":0} ] ');
  if (Json.peekDecodeOk() == false) { return 1.0; }
  console.log(rows[0].name);
  console.log(rows[0].n);
  console.log(rows.length());
  return 0.0;
} }"""
    main.write_text(source)
    libs = (rt, runtime / "naxus_list.c", runtime / "naxus_json.c", runtime / "naxus_map.c")
    ir = execute(binary, main, tmp, "constant-rows", 0, "日\n-7\n2\n", *libs)
    assert "call ptr @naxus_json_parse_value" not in ir
    main.write_text(source.replace('"name": "日", "n": -7', '"n": -7, "name": "日"'))
    ir = execute(binary, main, tmp, "reordered", 0, "日\n-7\n2\n", *libs)
    assert "call ptr @naxus_json_parse_value" in ir
    main.write_text(source.replace('"n":0', '"unknown":0'))
    ir = execute(binary, main, tmp, "invalid-row", 1, "", *libs)
    assert "call ptr @naxus_json_parse_value" in ir

    example = ROOT / "examples/decimal"
    (tmp / "errors.nx").write_text((example / "errors.nx").read_text())
    source = (example / "main.nx").read_text()
    prefix = source[:source.index("    console.log(")]
    main.write_text(prefix + """    console.log((1.234m).round(2, RoundingMode.HalfUp));
    console.log((-1.235m).round(2, RoundingMode.HalfUp));
    console.log((9.995m).round(2, RoundingMode.HalfUp));
    console.log((-0.004m).round(2, RoundingMode.HalfUp));
    console.log((1.25m).round(1, RoundingMode.HalfEven));
    console.log((3m).divide(2m, 1, RoundingMode.HalfUp));
    console.log(decimal(0));
    console.log(decimal(9));
    console.log(decimal(10));
    console.log(decimal(-3));
    return 0.0;
  }
}""")
    ir = execute(binary, main, tmp, "half-up", 0, "1.23\n-1.24\n10\n0\n1.2\n1.5\n0\n9\n10\n-3\n", rt)
    assert "call ptr @nx.decimal.halfup" in ir and "call ptr @nx.decimal.integer" in ir


def check_decimal_indices(binary, tmp):
    # Cover every digit pair, zero padding and transitions across powers of ten.
    (tmp / "numbers.nx").write_bytes((PROJECT / "src/codegen/llvm/numbers.nx").read_bytes())
    entry = tmp / "main.nx"
    indices = [100, 101, 109, 999, 1000, 10001, 1000000, 2147483647]
    entry.write_text("import { Numbers } from './numbers.nx';\n"
                     "class App { constructor(private numbers: Numbers) {} run() {\n"
                     "for (let i = 0; i < 100; i = i + 1) { console.log(this.numbers.decimal(i)); }\n"
                     + "".join(f"console.log(this.numbers.decimal({n}));\n" for n in indices)
                     + "return 0.0; } }")
    ir, exe = tmp / "decimal.ll", tmp / "decimal"
    run(binary, "compile", entry, ROOT / "packages", ir)
    run("clang", "-Wno-override-module", "-O2", ir, ROOT / "runtime/naxus_rt.c", "-o", exe)
    assert run(exe).splitlines() == [str(n) for n in [*range(100), *indices]]


def check_scopes(tmp):
    from scripts.compatibility.compat import survey

    def prefix(scope):
        if not scope:
            return ""
        return ("import { Scoped } from '@naxus/di/scoped'; "
                f"import {{ {scope} }} from './{scope.lower()}.nx';\n@Scoped({scope})\n")

    for owner, dependency, expected in [("", "One", "reject-match"), ("Two", "One", "reject-match"),
                                        ("One", "One", "compile-match"), ("One", "", "compile-match")]:
        folder = tmp / (owner + "-" + dependency)
        folder.mkdir()
        main = folder / "main.nx"
        main.write_text("import { Service } from './service.nx'; class App { run(){return 0.0;} }")
        for kind in ("One", "Two"):
            (folder / (kind.lower() + ".nx")).write_text("class " + kind + " {}")
        (folder / "dependency.nx").write_text(prefix(dependency) + "class Dependency {}")
        (folder / "service.nx").write_text(
            "import { Dependency } from './dependency.nx'; " + prefix(owner)
            + "class Service { constructor(private dep: Dependency) {} }")
        result = survey("scope", main, folder)
        assert set(result["status"].values()) == {expected}, result


def check_signatures(binary, tmp):
    # The same receiver is reached from two branches. The second caller
    # needs both overloads and the inferred result of an earlier method.
    (tmp / "leaf.nx").write_text("""
class Leaf {
  read(n: int): int { return n + 1; }
  read(n: double): double { return n + 2.0; }
  answer() { return this.read(18); }
}
""")
    for name, expr in [("Left", "this.leaf.read(21.0)"), ("Right", "double(this.leaf.answer())")]:
        (tmp / (name.lower() + ".nx")).write_text(
            "import { Leaf } from './leaf.nx'; class " + name
            + " { constructor(private leaf: Leaf) {} value(): double { return " + expr + "; } }")
    main = tmp / "main.nx"
    main.write_text("""
import { Left } from './left.nx';
import { Right } from './right.nx';
class App {
  constructor(private left: Left, private right: Right) {}
  run() { return this.left.value() + this.right.value(); }
}
""")
    ir = execute(binary, main, tmp, "diamond", 42, "", ROOT / "runtime/naxus_rt.c")
    assert ir.count("define internal i64 @Leaf.answer") == 1
    assert ir.count("define internal i64 @Leaf.read") == 1
    assert ir.count("define internal double @Leaf.read") == 1
    second = tmp / "right.nx"
    second.write_text(second.read_text().replace("double(this.leaf.answer())", "this.leaf.read(true)"))
    run(STAGE0, "check", main, status=1)
    run(binary, "check", main, ROOT / "packages", status=1)


def check_service_templates(binary, tmp):
    (tmp / "leaf.nx").write_text("class Leaf { add(x: int): int { return x + 1; } }")
    body = ("import { Leaf } from './leaf.nx'; class NAME { constructor(private leaf: Leaf) {} "
            "value(n: int): int { return this.leaf.add(n) + 2; } }")
    for name in ("Left", "Right", "Last"):
        (tmp / (name.lower() + ".nx")).write_text(body.replace("NAME", name))
    # The subsequent caller sees a normal signature for the reused receiver.
    (tmp / "other.nx").write_text(
        "import { Right } from './right.nx'; class Other { constructor(private right: Right) {} "
        "take(): int { return this.right.value(3); } }")
    main = tmp / "main.nx"
    program = """
import { Left } from './left.nx';
import { Right } from './right.nx';
import { Last } from './last.nx';
import { Other } from './other.nx';
class App {
  constructor(private left: Left, private right: Right, private last: Last, private other: Other) {}
  run() { return double(this.left.value(1) + this.right.value(2) + this.last.value(3) + this.other.take()); }
}
"""
    main.write_text(program)
    rt = ROOT / "runtime/naxus_rt.c"
    ir = execute(binary, main, tmp, "reused", 21, "", rt)
    for name in ("Left", "Right", "Last"):
        assert ir.count(f"define internal i64 @{name}.value") == 1
        assert f"call i64 @{name}.value" in ir
    main.write_text(program.replace("this.right.value(2)", "this.right.value(true)"))
    run(STAGE0, "check", main, status=1)
    assert "引数 `n`" in run(binary, "check", main, ROOT / "packages", status=1)
    main.write_text(program)
    right = tmp / "right.nx"
    right.write_text(body.replace("NAME", "Right").replace("+ 2", "+ 4"))
    changed = execute(binary, main, tmp, "changed", 25, "", rt)
    assert changed.count("freeze i64 2 ") == 2
    assert changed.count("freeze i64 4 ") == 1
    right.write_text(body.replace("NAME", "Right").replace("+ 2", "+ 0x04"))
    radix = execute(binary, main, tmp, "radix", 25, "", rt)
    assert "freeze i64" not in radix
    right.write_text(body.replace("NAME", "Right").replace("+ 2", "+ 2 + 2"))
    multiple = execute(binary, main, tmp, "multiple", 25, "", rt)
    assert "freeze i64" not in multiple
    right.write_text("class Right {}")
    run(binary, "check", main, ROOT / "packages", status=1)
    right.write_text(body.replace("NAME", "Right").replace("add(n)", "add(true)"))
    assert str(right) in run(binary, "check", main, ROOT / "packages", status=1)

    # Class-specific service state must remain independent.
    for name in ("Left", "Right"):
        (tmp / (name.lower() + ".nx")).write_text(
            "class " + name + " { private count: int; next(): int { this.count = this.count + 1; return this.count; } }")
    main.write_text("import { Left } from './left.nx'; import { Right } from './right.nx'; "
                    "class App { constructor(private a: Left, private b: Right) {} "
                    "run() { return double(this.a.next() + this.b.next()); } }")
    execute(binary, main, tmp, "state", 2, "", rt)

    main.write_text('class App { run() { console.log("再利用"); console.log("再利用"); return 0.0; } }')
    ir = execute(binary, main, tmp, "literals", 0, "再利用\n再利用\n", rt)
    assert "private unnamed_addr constant" in ir


def check_index_collisions(binary, tmp):
    # Both ends of each lookup chain have identical lengths and suffixes.
    # Four entries per receiver also exercise the large member table.
    imports, params = [], []
    for i in range(100, 236):
        name = f"Item{i}sharedname"
        path = name.lower() + ".nx"
        imports.append(f"import {{ {name} }} from './{path}';")
        params.append(f"private f{i}key: {name}")
        (tmp / path).write_text(
            f"class {name} {{ value(x: int): int {{ return x + {i - 100}; }} }}")
    main = tmp / "main.nx"
    program = ("\n".join(imports) + "\nclass App { constructor(" + ", ".join(params)
               + ") {} run() { return double(this.f100key.value(1) + this.f235key.value(1)); } }")
    main.write_text(program)
    execute(binary, main, tmp, "collisions", 137, "", ROOT / "runtime/naxus_rt.c")
    for invalid in (program.replace("this.f100key", "this.f999key"),
                    program.replace("item100sharedname.nx", "item235sharedname.nx")):
        main.write_text(invalid)
        run(STAGE0, "check", main, status=1)
        run(binary, "check", main, ROOT / "packages", status=1)


def check(binary, tmp):
    main = tmp / "main.nx"
    for index, (expr, code) in enumerate([("7.0", 7), ("2.0 + 3.0", 5), ("2.0 + (1.0 + 9.0)", 12)]):
        main.write_text("class App { run() { return " + expr + "; } }")
        ir = execute(binary, main, tmp, str(index), code, "")
        assert ir.count("fadd double") == expr.count("+")
    execute(binary, ROOT / "examples/main.nx", tmp, "original", 0, "naxus\n")
    main.write_text("import { Demo } from './demo.nx'; class App { constructor(private d: Demo) {} run() { return this.d.title(); } }")
    service = tmp / "demo.nx"
    service.write_text('class Demo { title(): string { return "言語"; } }')
    execute(binary, main, tmp, "injected", 0, "言語\n")
    service.write_text("class Demo { title(): double { return 3.0 + 6.0; } }")
    execute(binary, main, tmp, "numeric", 9, "")
    main.write_text("class App { run() { return unknown; } }")
    ir = tmp / "error.ll"
    for command in ("check", "compile"):
        output = [ir] if command == "compile" else []
        run(STAGE0, command, main, *(["-o", ir] if output else []), status=1)
        result = run(binary, command, main, ROOT / "packages", *output, status=1)
        assert result.splitlines() == [str(main), "1", "28", "未定義の変数です: unknown（class App.run()）"]
        assert not ir.exists()
    for source in ['class App { run() { return 1.0 + "x"; } }',
                   'class App { run(): double { return "x"; } }',
                   'class App { run() { return this.nope.title(); } }']:
        main.write_text(source)
        run(binary, "compile", main, ROOT / "packages", ir, status=1)
        assert not ir.exists()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        check_scopes(Path(tmp).resolve())
    for profile in ("debug", "release"):
        with TemporaryDirectory() as tmp:
            binary = PROJECT / "out" / profile / "naxus"
            check(binary, Path(tmp).resolve())
            check_loop_lowering(binary, Path(tmp).resolve())
            check_app_lowering(binary, Path(tmp).resolve())
            check_async_lowering(binary, Path(tmp).resolve())
            check_value_lowering(binary, Path(tmp).resolve())
            check_decimal_indices(binary, Path(tmp).resolve())
            check_signatures(binary, Path(tmp).resolve())
            check_service_templates(binary, Path(tmp).resolve())
            check_index_collisions(binary, Path(tmp).resolve())
        print(f"{profile}: llvm-as, native O0/O2, DI, diagnostics and no IR on failure passed")
