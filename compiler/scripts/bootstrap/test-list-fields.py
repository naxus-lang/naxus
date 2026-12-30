"""Check object and nested record ownership through the SDK backends."""
import argparse
from functools import partial
import os
from pathlib import Path
import re
import runpy
import signal
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument

ROOT = Path(__file__).resolve().parents[2]
CLANG = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
RECORD = "struct Group { names: List<string>; }"
OBJECT = """object Group {
  private names: List<string>;
  same(): Group { return this; }
  count(): int { return this.names.length(); }
}"""
NEW = "new Group { names: new List<string> {} }"
LOCAL = f"let row = {NEW};"
MIXED = "struct Group { names: List<string>; label: string; active: boolean; count: int; more: List<string>; }"
METHODS = """
  read(value: string): List<string> {
    let xs = new List<string> {};
    xs.add(value);
    return xs;
  }
  create(): Group {
    return new Group { more: this.read("後"), count: 42, label: "表題",
                       names: this.read("前"), active: true };
  }
  relay(): Group { return this.create(); }
  append(item: Group): void { item.names.add("日本語"); }
  make(early: boolean): Group {
    let item = this.relay();
    if (early) { return item; }
    this.append(item);
    return item;
  }
"""
BODY = """
    let first = this.make(true);
    let second = this.make(false);
    let moved = first;
    this.append(moved);
    if (moved.active) { console.log(moved.label); }
    console.log(moved.count);
    console.log(moved.names[0]);
    console.log(moved.more[0]);
    console.log(second.names[1]);
    console.log(moved.names.length());
"""
EXPECTED = "表題\n42\n前\n後\n日本語\n2\n"


def manifest(target):
    assert target in ("native", "js")
    text = 'name="probe"\nversion="1"\n'
    return text if target == "native" else text + 'target="js"\n'


def write(folder, target, record, methods, body):
    (folder / "naxus.toml").write_text(manifest(target))
    (folder / "group.nx").write_text(record)
    (folder / "main.nx").write_text('import { Group } from "./group.nx";\n'
                                    f'class App {{\n{methods}\n  run() {{ {body}\n    return 0.0; }}\n}}\n')


def command(cwd, *args, error=None, env=None):
    if isinstance(args[0], Path) and args[0].name == "naxus":
        # The shell may have another SDK selected, including the Native SDK
        # when this particular case is using the private JS driver.
        env = {**(os.environ if env is None else env), "NAXUS_SDK": str(args[0].parent.parent)}
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=60, env=env)
    if error is None:
        assert p.returncode == 0, p
    else:
        assert p.returncode == 1 and error in p.stdout + p.stderr, p
    return p


def build(folder, cli, target, expected):
    command(folder, cli, "check")
    for profile in ("debug", "release"):
        command(folder, cli, "build", *(["--release"] if profile == "release" else []))
        out = folder / "out" / profile
        executable = ["node", out / "main.mjs"] if target == "js" else [out / "probe"]
        result = command(folder, *executable)
        assert result.stdout == expected, result
        if target == "js":
            code = (out / "main.mjs").read_text()
            assert "document." not in code and "nxMount" not in code


def tracked(folder, sdk, expected, error=None, inject=False, *, development=None):
    ir = folder / "probe.ll"
    ir.unlink(missing_ok=True)
    command(folder, sdk / "bin/naxus-compiler", "compile", folder / "main.nx", sdk / "packages", ir)
    command(folder, "llvm-as", ir, "-o", os.devnull)
    if (folder / "group.nx").exists() and "struct Group" in (folder / "group.nx").read_text():
        assert "@copy.Group(" not in ir.read_text()
    instrument(ir)
    # Compile the same client IR against both implementations. Reuse neither
    # the binary nor the failure count when checking the second build.
    reference = sweep(folder, ir, expected, error, inject, ["runtime/naxus_list.c"])
    if development is not None:
        result = sweep(folder, ir, expected, error, inject, development)
        assert reference == result, (reference, result)


def sweep(folder, ir, expected, error, inject, sources):
    binary = folder / "tracked"
    profiles = []
    for opt in ("-O0", "-O2"):
        command(ROOT, *CLANG, "-Wno-override-module", opt, "-fsanitize=address", "-DNX_ALLOC_PROFILE",
                "-include", "scripts/track-alloc.h", "scripts/track-alloc.c", ir,
                "runtime/naxus_rt.c", *sources, "-o", binary)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        p = command(folder, binary, env=env, error=error)
        assert p.stdout == expected and p.stderr.endswith("remaining=0 live=0\n"), p
        profiles.append(p.stderr)
        if inject:
            count = int(re.search(r"allocations=(\d+)", p.stderr)[1])
            assert count > 10
            for point in range(1, count + 1):
                env["NX_FAIL_AT"] = str(point)
                fail = command(folder, binary, env=env, error="OutOfMemoryError")
                assert fail.stderr.endswith("remaining=0 live=0\n"), (point, fail)
            print(opt, count, "allocation failures rolled back")
    return profiles


def embedded_zero(folder, sdk, target):
    # Construct NUL at runtime, using a JSON escape for the JS backend
    # where the Native stream binding is unavailable.
    methods = ""
    setup = r"""let input = Json.decode<Group>('{"names":["\u0000"]}');
    let zero = input.names[0];"""
    if target == "native":
        methods = "constructor(private streams: StandardStreams) {}"
        setup = "let zero = this.streams.ascii(0);"
    body = LOCAL + setup + """
    let trailing = "AA" + zero;
    let middle = "二" + zero + "Z";
    let values = new List<string> {};
    values.add(trailing);
    console.log(trailing.byteLength());
    console.log(values[0].byteLength());
    row.names.add(values[0]);
    for (let i = 0; i < 17; i = i + 1) { row.names.add(row.names[0]); }
    row.names[0] = middle;
    row.names[0] = row.names[0];
    console.log(row.names[0].byteLength());
    console.log(row.names[17].byteLength());
    if (row.names[0] == middle) { console.log("equal"); }
    if (row.names[17] != "AA") { console.log("distinct"); }"""
    expected = "3\n3\n5\n3\nequal\ndistinct\n"
    if target == "native":
        # A nested record in a List uses the generated clone helper.
        body += """
    let groups = new List<Group> {};
    groups.add(row);
    row.names[0] = "changed";
    console.log(groups[0].names[0].byteLength());
    console.log(groups[0].names[17].byteLength());"""
        expected += "5\n3\n"
    write(folder, target, RECORD, methods, body)
    if target == "native":
        main = folder / "main.nx"
        main.write_text("import { StandardStreams } from '@naxus/io/standard-streams';\n" + main.read_text())
    build(folder, sdk / "bin/naxus", target, expected)


def positive(folder, sdk, target, track):
    cli = sdk / "bin/naxus"
    write(folder, target, RECORD, "", LOCAL + """
    row.names.add("first");
    for (let i = 1; i < 65; i = i + 1) {
      row.names.add(row.names[0]);
    }
    let moved = row;
    console.log(moved.names.length());
    console.log(moved.names[8]);
    console.log(moved.names[64]);""")
    build(folder, cli, target, "65\nfirst\nfirst\n")
    write(folder, target, MIXED, METHODS, BODY)
    build(folder, cli, target, EXPECTED)
    if target == "native":
        track(folder, sdk, EXPECTED, inject=True)
        assert "@naxus_list_string_set(" not in (folder / "probe.ll").read_text()
    write(folder, target, RECORD, """
  make(): Group {
    let row = new Group { names: new List<string> {} };
    row.names.add("日本語");
    return row;
  }
  show(row: Group): void { console.log(row.names[0]); }
""", LOCAL + 'console.log(row.names.length()); this.show(this.make());')
    build(folder, cli, target, "0\n日本語\n")
    if target == "native":
        write(folder, target, MIXED, METHODS, """
    for (let i = 0; i < 100; i = i + 1) {
      let item = this.make(true);
      this.append(item);
      this.make(false);
    }""")
        track(folder, sdk, "")
        (folder / "syntax-error.nx").write_text("struct SyntaxError { phase: string; offset: int; }")
        methods = METHODS.replace("xs.add(value);", '''if (value == "前") {
      throw new SyntaxError { phase: "parse", offset: 12 };
    }
    xs.add(value);''')
        write(folder, target, MIXED, methods, BODY)
        main = folder / "main.nx"
        main.write_text('import { SyntaxError } from "./syntax-error.nx";\n' + main.read_text())
        track(folder, sdk, "", error="unhandled error")
        write(folder, target, OBJECT, "", '''let xs = new List<string> {};
    xs.add("local");
    let g = new Group { names: xs };
    console.log(g.same().count());''')
        build(folder, cli, target, "1\n")
        track(folder, sdk, "1\n")


def replacements(folder, sdk, target, track):
    cli = sdk / "bin/naxus"
    write(folder, target, RECORD, """
  replace(xs: List<string>, old: string): string {
    xs[0] = "変更";
    return old;
  }
  grow(xs: List<string>): string {
    for (let i = 0; i < 17; i = i + 1) { xs.add("extra"); }
    return "grown";
  }
  both(a: string, b: string): void {
    console.log(a);
    console.log(b);
  }
""", LOCAL + """
    row.names.add("original");
    row.names.add("second");
    let old = row.names[0];
    row.names[0] = row.names[1];
    row.names[1] = row.names[1];
    console.log(old);
    console.log(row.names[0]);
    this.both(row.names[0], this.replace(row.names, row.names[0]));
    console.log(row.names[0]);
    row.names[1] = this.grow(row.names);
    console.log(row.names[1]);
    console.log(row.names[18]);
    for (let j = 0; j < 3; j = j + 1) { row.names[1] = row.names[0]; }
    console.log(row.names[1]);""")
    expected = "original\nsecond\nsecond\nsecond\n変更\ngrown\nextra\n変更\n"
    build(folder, cli, target, expected)
    if target == "native":
        track(folder, sdk, expected, inject=True)
        ir = (folder / "probe.ll").read_text()
        assert "call i32 @naxus_list_string_set(" in ir
        # Only the two arguments whose values cross the nested call
        # require a snapshot. Direct replacement already copies its input.
        assert ir.count("call ptr @naxus_string_dup(ptr %listView") == 2
    write(folder, target, RECORD, "", LOCAL + 'row.names.add("x"); row.names[0] = 1;')
    for action in ("check", "build"):
        command(folder, cli, action, error="assignment type mismatch")
    for index in ("-1", "1"):
        write(folder, target, RECORD, "", LOCAL + f'row.names.add("ok"); row.names[{index}] = "bad";')
        for mode in ("debug", "release"):
            command(folder, cli, "build", *(["--release"] if mode == "release" else []))
            out = folder / "out" / mode
            if target == "js":
                command(folder, "node", out / "main.mjs", error="List index out of bounds")
            else:
                p = subprocess.run([out / "probe"], cwd=folder, capture_output=True, timeout=10)
                assert p.returncode in (-signal.SIGTRAP, -signal.SIGILL), p
    print(target, "string list replacement, aliasing, argument order and bounds verified")



def bounds(folder, cli, target):
    for index in ("-1", "1"):
        write(folder, target, RECORD, "", LOCAL + f'row.names.add("ok"); console.log(row.names[{index}]);')
        command(folder, cli, "build")
        out = folder / "out/debug"
        if target == "js":
            command(folder, "node", out / "main.mjs", error="List index out of bounds")
        else:
            # The runtime uses llvm.trap for a dynamic list index violation.
            failed = subprocess.run([out / "probe"], cwd=folder, capture_output=True, timeout=10)
            assert failed.returncode in (-signal.SIGTRAP, -signal.SIGILL), failed


def diagnose(folder, cli, expected):
    messages = []
    for args in [("check",), ("build",), ("build", "--release"),
                 ("editor", folder / "main.nx", "diagnostics", "0")]:
        p = command(folder, cli, *args, error=expected)
        lines = (p.stdout + p.stderr).splitlines()
        while lines and lines[0] == "source":
            del lines[:2]
        if expected is not None:
            assert lines[0].endswith(".nx") and int(lines[1]) > 0 and int(lines[2]) > 0, p
            messages.append(lines[:4])
        elif args[0] == "editor":
            assert not lines, p
    assert all(m == messages[0] for m in messages), messages


def service_fields(folder, sdk, js, track):
    case = folder / "service"
    shutil.copytree(Path(__file__).parent / "fixtures/composed/service", case)
    catalog = case / "catalog.nx"
    source = catalog.read_text()
    for target, driver in (("js", js), ("native", sdk)):
        cli = driver / "bin/naxus"
        (case / "naxus.toml").write_text(manifest(target))
        build(case, cli, target, "2\n1\n")
        diagnose(case, cli, None)
        for initializer, reason in [
            ("", "expected owned object initializer"),
            (" = this.create()", "unsupported owned object initializer"),
            (" = new List<string>()", "unsupported owned object initializer"),
        ]:
            catalog.write_text(source.replace(" = new EntryBox {}", initializer, 1))
            diagnose(case, cli, reason)
        for method, reason in [
            ("steal(): EntryBox { return this.left; }", "cannot return borrowed object"),
            ("copy(): void { let box = this.left; box.add(); }", "cannot move borrowed field"),
            ("copy(): void { this.left = this.right; }", "unsupported collection assignment"),
        ]:
            catalog.write_text(source.replace("class Catalog {", "class Catalog { " + method))
            diagnose(case, cli, reason)
        # Forwarded private fields still resolve in their declaring file.
        (case / "base-catalog.nx").write_text(
            source.replace("Catalog", "BaseCatalog").replace("EntryBox", "Bucket")
                  .replace("import { Bucket }", "import { EntryBox as Bucket }"))
        catalog.write_text("import { BaseCatalog } from './base-catalog.nx';\nclass Catalog extends BaseCatalog {}")
        build(case, cli, target, "2\n1\n")
        diagnose(case, cli, None)
        catalog.write_text(source)
    cli = sdk / "bin/naxus"
    track(case, sdk, "2\n1\n", inject=True)

    # The inner request starts with fresh lists. Closing it keeps the
    # outer request's two fields alive and independent until its own exit.
    (case / "main.nx").write_text((case / "scoped.nx").read_text())
    catalog.write_text("import { Scoped } from '@naxus/di/scoped';\n"
                       "import { LocalScope } from './local-scope.nx';\n" +
                       source.replace("class Catalog", "@Scoped(LocalScope)\nclass Catalog"))
    build(case, cli, "native", "1\n3\n2\n1\n")
    diagnose(case, cli, None)
    track(case, sdk, "1\n3\n2\n1\n", inject=True)
    # Equivalent names on a base and derived class identify one scope.
    (case / "base-catalog.nx").write_text(catalog.read_text().replace("class Catalog", "class BaseCatalog"))
    service = """import { Scoped } from '@naxus/di/scoped';
import { LocalScope as Nearby } from './local-scope.nx';
import { BaseCatalog } from './base-catalog.nx';
@Scoped(Nearby)
class Catalog extends BaseCatalog {}
"""
    catalog.write_text(service)
    build(case, cli, "native", "1\n3\n2\n1\n")
    diagnose(case, cli, None)
    (case / "other-scope.nx").write_text("class OtherScope {}")
    catalog.write_text(service.replace("LocalScope as", "OtherScope as").replace("local-scope", "other-scope"))
    diagnose(case, cli, "cannot change inherited DI scope")


def composed(folder, sdk, js, track):
    cli = sdk / "bin/naxus"
    js_cli = js / "bin/naxus"
    fixtures = Path(__file__).parent / "fixtures/composed"
    for name, expected in [
        ("counter", "記録二先\n1\n1\n先\n記録A一\n2\n2\n一\nC初\n4\n"),
        ("plain", "1\n1\n"),
        ("defaults", "20\n初\n3\n0\n2\n0\n5\n4\n京都\n"),
        ("records", "1\n甲\n甲\n甲\n甲\n乙\n乙\n乙\n1\n甲\n乙\n乙\n乙\n乙\n乙\n乙\n乙\n丙\n2\n"),
    ]:
        case = folder / name
        shutil.copytree(fixtures / name, case)
        project = case / "naxus.toml"
        project.write_text(manifest("native"))
        build(case, cli, "native", expected)
        diagnose(case, cli, None)
        track(case, sdk, expected, inject=True)
        project.write_text(manifest("js"))
        if name == "defaults":
            build(case, js_cli, "js", expected)
            diagnose(case, js_cli, None)
        else:
            for action in ("check", "build"):
                command(case, js_cli, action, error="NX2603")
        project.write_text(manifest("native"))

    case = folder / "defaults"
    settings = case / "settings.nx"
    original = settings.read_text()
    for old, new, reason in [
        ("limit: int = 20", "limit: int", "missing or extra fields"),
        ("limit: int = 20", "limit: int = this.load()", "unsupported struct initializer"),
        ('"1", "初"', '10, "初"', "wrong list element"),
        ("limit: int = 20", 'limit: int = "20"', "unsupported struct initializer"),
        ("\n}", "\n  limit: int = 2;\n}", "duplicate member"),
    ]:
        assert old in original
        settings.write_text(original.replace(old, new))
        diagnose(case, cli, reason)
    settings.write_text(original)

    case = folder / "counter"
    main = case / "main.nx"
    source = main.read_text()
    for old, new, reason in [
        ("title: title", "", "missing or extra fields"),
        ("let moved = parent;", "let moved = parent; parent.show();", "移動済み"),
        ("let moved = parent;", "book.record(title); let moved = parent;", "移動済み"),
        ("console.log(c.first());", "console.log(steps.length());", "移動済み"),
        ("class App {", 'class App { wrap(book: Ledger): Archive { '
                       'return new Archive { child: book, tag: "" }; }', "cannot move a borrow"),
        ("let parent =", 'for (let i = 0; i < 2; i = i + 1) { '
                         'let p = new Archive { child: book, tag: "" }; } let parent =',
         "cannot move across loop"),
    ]:
        main.write_text(source.replace(old, new))
        diagnose(case, cli, reason)
    main.write_text(source.replace('let book = new Ledger { title: title };', '')
                    .replace('child: book', 'child: new Ledger { title: title }'))
    build(case, cli, "native", "記録二先\n1\n1\n先\n記録A一\n2\n2\n一\nC初\n4\n")
    main.write_text(source)
    ledger = case / "ledger.nx"
    declaration = ledger.read_text()
    for value in ["true", "this.total()", "new List<string>()"]:
        ledger.write_text(declaration.replace("= 0", "= " + value))
        diagnose(case, cli, "unsupported object initializer")
    ledger.write_text(declaration.replace("private title: string;", "private other: Ledger;"))
    diagnose(case, cli, "cyclic object ownership")
    ledger.write_text("import { Archive } from './archive.nx';\n" +
                      declaration.replace("private title: string;", "private parent: Archive;"))
    diagnose(case, cli, "import cycle")
    ledger.write_text(declaration)
    for file in (fixtures / "partial").glob("*.nx"):
        shutil.copyfile(file, case / file.name)
    track(case, sdk, "", error="unhandled error")


def imported(folder, cli, target):
    service = folder / "service.nx"
    header = 'import { Group } from "./group.nx";\n'
    write(folder, target, RECORD, "", "")
    main = folder / "main.nx"
    main.write_text('import { Service } from "./service.nx";\n'
                    'class App { constructor(private s: Service) {} '
                    'run() { let g = this.s.make(); console.log(g.names[0]); return 0.0; } }')
    service.write_text(header + 'class Service { make(): Group { '
                       'let g = new Group { names: new List<string> {} }; '
                       'g.names.add("test"); return g; } }')
    build(folder, cli, target, "test\n")
    (folder / "group.nx").write_text(OBJECT)
    service.write_text(header + 'class Service { make(): Group { let xs = new List<string> {}; '
                       'return new Group { names: xs }; } }')
    main.write_text(main.read_text().replace("g.names[0]", "g.count()"))
    build(folder, cli, target, "0\n")
    (folder / "group.nx").write_text(RECORD)
    service.write_text(header + 'object Service { private rows: List<Group>; '
                       'count(): int { return this.rows.length(); } }')
    main.write_text('import { Service } from "./service.nx";\n'
                    'class App { bad(s: Service): int { return s.count(); } run() { return 0.0; } }')
    if target == "native":
        build(folder, cli, target, "")
    else:
        command(folder, cli, "check", error="NX2603")


def invalid():
    yield RECORD, "", LOCAL + "let moved = row; console.log(row.names.length());", "移動済み"
    yield RECORD, "", LOCAL + "let b = new Group { names: row.names };", "expected fresh list field"
    yield RECORD, "", "let xs = new List<string> {}; let row = new Group { names: xs };", "expected fresh list field"
    yield RECORD, "", LOCAL + "row.names = new List<string> {};", "unsupported owning record address"
    yield RECORD, "", LOCAL + "let xs = row.names;", "cannot move borrowed"
    yield RECORD, "", LOCAL + "let xs = new List<Group> {}; xs.add(row); let v = xs; xs.add(row);", "移動済み"
    yield RECORD, "", LOCAL + "let map = new Map<string, Group> {};", "unsupported map value"
    yield RECORD, "", LOCAL + "if (true) { let b = row; }", "unsupported conditional record move"
    yield RECORD, "", LOCAL + f"row = {NEW};", "cannot replace owning record"
    yield RECORD, "bad(xs: List<string>): Group { return new Group { names: xs }; }", LOCAL, "expected fresh list field"
    yield RECORD, "bad(row: Group): Group { return row; }", LOCAL, "borrow escapes"
    yield RECORD, f"bad(row: Group): Group {{ if (true) {{ return row; }} return {NEW}; }}", LOCAL, "borrow escapes"
    yield RECORD, "bad(row: Group): List<string> { return row.names; }", LOCAL, "expected owned list"
    yield RECORD, "bad(row: Group): void { let copied = row; }", LOCAL, "cannot move borrowed record"
    yield RECORD, "bad(rows: List<Group>): List<Group> { return rows; }", LOCAL, "expected new local list"
    yield RECORD, "bad(): List<Group> { return new List<string> {}; }", LOCAL, "expected List:Group result"
    for field in ["List<int>", "List<string>?"]:
        yield RECORD.replace("List<string>", field), "", LOCAL, "unsupported field type"
    yield RECORD.replace("names:", "names?:"), "", LOCAL, "unsupported optional list field"
    yield '@Repr("C") ' + RECORD, "", LOCAL, "unsupported field type"
    yield RECORD.replace("struct", "view"), "", LOCAL, "unsupported field type"
    yield RECORD.replace("Group", "Group<T>"), "", LOCAL, "unsupported field type"
    for statement in ["return new Group { names: xs };", "let g = new Group { names: xs }; return g;"]:
        methods = "bad(xs: List<string>): Group { " + statement + " }"
        yield OBJECT, methods, "let g = this.bad(new List<string> {}); console.log(g.count());", "cannot move list parameter"


def transfers(folder, cli, target):
    # These programs previously failed before the backend saw their types.
    # Keep the exact inputs and exercise both fallthrough return forms.
    methods = """
      empty(): List<Group> { return new List<Group> {}; }
      read(rows: List<Group>): void { console.log(rows[0].names[0]); }
      pick(first: boolean): List<Group> {
        let local = new List<Group> {};
        if (first) { return local; }
        return this.empty();
      }
    """
    write(folder, target, RECORD, methods, LOCAL + """
      row.names.add("stored");
      let xs = new List<Group> {};
      xs.add(row);
      this.read(xs);
      console.log(this.pick(true).length());
      console.log(this.pick(false).length());""")
    if target == "native":
        build(folder, cli, target, "stored\n0\n0\n")
    else:
        for action in ("check", "build"):
            command(folder, cli, action, error="NX2603")
    for statement in ["return new Group { names: xs };", "let g = new Group { names: xs }; return g;"]:
        methods = "make(): Group { let xs = new List<string> {}; " + statement + " }"
        write(folder, target, OBJECT, methods, "let g = this.make(); console.log(g.count());")
        build(folder, cli, target, "0\n")


def negative(folder, cli, target):
    for n, (record, methods, body, error) in enumerate(invalid(), 1):
        write(folder, target, record, methods, body)
        for action in ["check", "build"]:
            p = command(folder, cli, action, error=error)
            assert re.search(r"(main|group)\.nx\n[1-9]\d*\n[1-9]\d*\n", p.stdout + p.stderr), p
    print(target, n, "invalid programs rejected at check and build")


def test(native, js, *, compare_storage=False):
    for target, sdk in (("native", native), ("js", js)):
        with TemporaryDirectory() as temp, TemporaryDirectory() as work:
            folder = Path(temp).resolve()
            track = tracked
            if target == "native":
                if compare_storage:
                    from list_member import tracked_sources
                    sources = tracked_sources(sdk, Path(work).resolve(), "development")
                    track = partial(tracked, development=sources)
                service_fields(folder, sdk, js, track)
                composed(folder, sdk, js, track)
            embedded_zero(folder, sdk, target)
            positive(folder, sdk, target, track)
            replacements(folder, sdk, target, track)
            bounds(folder, sdk / "bin/naxus", target)
            transfers(folder, sdk / "bin/naxus", target)
            imported(folder, sdk / "bin/naxus", target)
            negative(folder, sdk / "bin/naxus", target)


if __name__ == "__main__":
    # Only the private comparison SDK accepts a standalone JS application.
    # Exercise the actual Native driver, including its normal manifest.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("comparison", type=Path, nargs="?")
    parser.add_argument("--compare-storage", action="store_true",
                        help="Repeat allocation and failure checks with the development List methods")
    args = parser.parse_args()
    sdk = args.sdk.resolve()
    if args.comparison:
        test(sdk, args.comparison.resolve(), compare_storage=args.compare_storage)
    else:
        with TemporaryDirectory() as temp:
            js = Path(temp).resolve() / "comparison"
            runpy.run_path(str(Path(__file__).with_name("build-comparison.py")))["build"](sdk, js)
            test(sdk, js, compare_storage=args.compare_storage)
