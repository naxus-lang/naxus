"""Check ownership of List<string> fields through both SDK backends."""
import os
from pathlib import Path
import re
import signal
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


def write(folder, target, record, methods, body):
    (folder / "naxus.toml").write_text('name="probe"\nversion="1"\ntype="application"\n'
                                       f'entry="main.nx"\ntarget="{target}"\n')
    (folder / "group.nx").write_text(record)
    (folder / "main.nx").write_text('import { Group } from "./group.nx";\n'
                                    f'class App {{\n{methods}\n  run() {{ {body}\n    return 0.0; }}\n}}\n')


def command(cwd, *args, error=None, env=None):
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


def tracked(folder, sdk, expected, error=None, inject=False):
    ir = folder / "probe.ll"
    ir.unlink(missing_ok=True)
    command(folder, sdk / "bin/naxus-compiler", "compile", folder / "main.nx", sdk / "packages", ir)
    command(folder, "llvm-as", ir, "-o", os.devnull)
    assert "@copy.Group(" not in ir.read_text()
    instrument(ir)
    binary = folder / "tracked"
    for opt in ("-O0", "-O2"):
        command(ROOT, *CLANG, "-Wno-override-module", opt, "-fsanitize=address", "-DNX_ALLOC_PROFILE",
                "-include", "scripts/track-alloc.h", "scripts/track-alloc.c", ir,
                "runtime/naxus_rt.c", "runtime/naxus_list.c", "-o", binary)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        p = command(folder, binary, env=env, error=error)
        assert p.stdout == expected and p.stderr.endswith("remaining=0 live=0\n"), p
        if inject:
            count = int(re.search(r"allocations=(\d+)", p.stderr)[1])
            assert count > 10
            for point in range(1, count + 1):
                env["NX_FAIL_AT"] = str(point)
                fail = command(folder, binary, env=env, error="OutOfMemoryError")
                assert fail.stderr.endswith("remaining=0 live=0\n"), (point, fail)
            print(opt, count, "allocation failures rolled back")


def positive(folder, sdk, target):
    cli = sdk / "bin/naxus"
    write(folder, target, MIXED, METHODS, BODY)
    build(folder, cli, target, EXPECTED)
    if target == "native":
        tracked(folder, sdk, EXPECTED, inject=True)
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
        tracked(folder, sdk, "")
        (folder / "syntax-error.nx").write_text("struct SyntaxError { phase: string; offset: int; }")
        methods = METHODS.replace("xs.add(value);", '''if (value == "前") {
      throw new SyntaxError { phase: "parse", offset: 12 };
    }
    xs.add(value);''')
        write(folder, target, MIXED, methods, BODY)
        main = folder / "main.nx"
        main.write_text('import { SyntaxError } from "./syntax-error.nx";\n' + main.read_text())
        tracked(folder, sdk, "", error="unhandled error")
        write(folder, target, OBJECT, "", '''let xs = new List<string> {};
    xs.add("local");
    let g = new Group { names: xs };
    console.log(g.same().count());''')
        build(folder, cli, target, "1\n")
        tracked(folder, sdk, "1\n")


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
    for action in ("check", "build"):
        command(folder, cli, action, error="unsupported object ownership transfer")
    (folder / "group.nx").write_text(RECORD)
    service.write_text(header + 'object Service { private rows: List<Group>; '
                       'count(): int { return this.rows.length(); } }')
    main.write_text('import { Service } from "./service.nx";\n'
                    'class App { bad(s: Service): int { return s.count(); } run() { return 0.0; } }')
    command(folder, cli, "check", error="unsupported list of owning records")


def invalid():
    yield RECORD, "", LOCAL + "let moved = row; console.log(row.names.length());", "移動済み"
    yield RECORD, "", LOCAL + "let b = new Group { names: row.names };", "expected fresh list field"
    yield RECORD, "", "let xs = new List<string> {}; let row = new Group { names: xs };", "expected fresh list field"
    yield RECORD, "", LOCAL + "row.names = new List<string> {};", "unsupported owning record address"
    yield RECORD, "", LOCAL + "let xs = row.names;", "cannot move borrowed"
    yield RECORD, "", LOCAL + "let xs = new List<Group> {}; xs.add(row);", "unsupported list of owning records"
    yield RECORD, "", LOCAL + "let map = new Map<string, Group> {};", "unsupported map value"
    yield RECORD, "", LOCAL + "if (true) { let b = row; }", "unsupported conditional record move"
    yield RECORD, "", LOCAL + f"row = {NEW};", "cannot replace owning record"
    yield RECORD, "bad(xs: List<string>): Group { return new Group { names: xs }; }", LOCAL, "expected fresh list field"
    yield RECORD, "bad(row: Group): Group { return row; }", LOCAL, "borrow escapes"
    yield RECORD, f"bad(row: Group): Group {{ if (true) {{ return row; }} return {NEW}; }}", LOCAL, "borrow escapes"
    yield RECORD, "bad(row: Group): List<string> { return row.names; }", LOCAL, "expected owned list"
    yield RECORD, "bad(row: Group): void { let copied = row; }", LOCAL, "cannot move borrowed record"
    yield RECORD, "bad(rows: List<Group>): void {}", LOCAL, "unsupported list of owning records"
    yield RECORD, "bad(): List<Group> { return new List<Group> {}; }", LOCAL, "unsupported list of owning records"
    for field in ["List<int>", "List<string>?"]:
        yield RECORD.replace("List<string>", field), "", LOCAL, "unsupported field type"
    yield RECORD.replace("names:", "names?:"), "", LOCAL, "unsupported optional list field"
    yield '@Repr("C") ' + RECORD, "", LOCAL, "unsupported field type"
    yield RECORD.replace("struct", "view"), "", LOCAL, "unsupported field type"
    yield RECORD.replace("Group", "Group<T>"), "", LOCAL, "unsupported field type"
    for statement in ["return new Group { names: xs };", "let g = new Group { names: xs }; return g;"]:
        methods = "bad(): Group { let xs = new List<string> {}; " + statement + " }"
        yield OBJECT, methods, "let g = this.bad(); console.log(g.count());", "unsupported object ownership transfer"


def negative(folder, cli, target):
    for n, (record, methods, body, error) in enumerate(invalid(), 1):
        write(folder, target, record, methods, body)
        for action in ["check", "build"]:
            p = command(folder, cli, action, error=error)
            assert re.search(r"(main|group)\.nx\n[1-9]\d*\n[1-9]\d*\n", p.stdout + p.stderr), p
    print(target, n, "invalid programs rejected at check and build")


if __name__ == "__main__":
    sdk = Path(sys.argv[1]).resolve()
    for target in ("native", "js"):
        with TemporaryDirectory() as temp:
            folder = Path(temp).resolve()
            positive(folder, sdk, target)
            bounds(folder, sdk / "bin/naxus", target)
            imported(folder, sdk / "bin/naxus", target)
            negative(folder, sdk / "bin/naxus", target)
