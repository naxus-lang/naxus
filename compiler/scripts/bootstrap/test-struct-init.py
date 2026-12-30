"""Compare ordinary struct literals across both generators, check and stdio LSP."""
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools/lsp/scripts"))
from lsp_client import position, session

MANIFEST = 'name="options"\nversion="1"\n'
ROW = """struct Options {
  width: int;
  size?: int;
  flag?: boolean;
  title?: string;
  limit: int = 42;
  enabled?: boolean = true;
}
"""
IMPORTS = "import { Options } from './options.nx';\n"
PROGRAM = IMPORTS + """class App {
  inspect(item: Options): int {
    if (item.size == null) { return item.width; }
    return item.size;
  }
  run() {
    let first = new Options { width: 10 };
    let second: Options = { width: 10 };
    let third: Options = { width: 10, size: null, flag: null, title: null };
    if (first.size != null) { return 1.0; }
    if (second.flag != null) { return 2.0; }
    if (third.title != null) { return 3.0; }
    if (first.enabled == null) { return 4.0; }
    if (first.enabled != true) { return 5.0; }
    let zero: Options = { title: "", flag: false, width: 0, size: 0, enabled: null };
    if (zero.enabled != null) { return 6.0; }
    if (zero.flag != null) { if (zero.flag) { return 7.0; } }
    else { return 8.0; }
    if (zero.size != null) {
      if (zero.flag != null) { if (zero.flag) { return 9.0; } }
      if (zero.size != 0) { return 10.0; }
    }
    let label = zero.title;
    if (label != null) { console.log("[" + label + "]"); }
    console.log(first.limit, second.limit, third.limit);
    console.log(this.inspect(first), this.inspect(second), this.inspect(third));
    console.log(this.inspect(zero), this.inspect({ width: 80, size: 9 }));
    console.log(this.inspect(new Options { width: 8, size: 3 }));
    return 0.0;
  }
}
"""
EXPECTED = "[]\n42\n42\n42\n10\n10\n10\n0\n9\n3\n"


def invoke(app, sdk, *args, error=None):
    proc = subprocess.run([sdk / "bin/naxus", *args], cwd=app, text=True, timeout=30,
                          capture_output=True, env=dict(os.environ, NAXUS_SDK=str(sdk)))
    output = proc.stdout + proc.stderr
    if error is None:
        assert proc.returncode == 0, proc
    else:
        assert proc.returncode == 1 and error in output, proc
    return output


SERVICE = IMPORTS + """import { Other } from './other.nx';
class Printer {
  read(item: Options): int {
    if (item.size == null) { return item.limit; }
    return item.size;
  }
  select(n: int, item: Options): int { return item.width + n; }
  select(n: string, item: Other): int { return item.width; }
}
"""
CALLER = """import { Printer } from './printer.nx';
class App {
  constructor(private printer: Printer) {}
  run() {
    console.log(this.printer.read({ width: 9 }), this.printer.read({ width: 8, size: 0 }));
    console.log(this.printer.select(1, { width: 2 }), this.printer.select("a", { width: 5 }));
    return 0.0;
  }
}
"""


def execute(app, sdk, js, program, expected):
    (app / "naxus.toml").write_text(MANIFEST + ('target="js"\n' if js else ""))
    (app / "main.nx").write_text(program)
    invoke(app, sdk, "check")
    for mode, flags in (("debug", []), ("release", ["--release"])):
        invoke(app, sdk, "build", *flags)
        out = app / "out" / mode
        cmd = ["node", out / "main.mjs"] if js else [out / "options"]
        proc = subprocess.run(cmd, cwd=app, text=True, capture_output=True, timeout=10)
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, expected, ""), proc
        print(cmd, "OK", flush=True)


def diagnostics(app, sdk):
    (app / "naxus.toml").write_text(MANIFEST)
    source = app / "main.nx"
    source.write_text(PROGRAM)
    cases = [("let x = |{ width: 1 }", "expected a concrete struct type")]
    for start in ("let x: Options = ", "let x = new Options "):
        missing = start + "|{}"
        if "new" in start:
            missing = start.replace("Options", "|Options") + "{}"
        cases.extend([(missing, "missing or extra fields"),
                      (start + "{ width: 1, |other: 2 }", "unknown field"),
                      (start + "{ width: 1, |width: 2 }", "duplicate field"),
                      (start + '{ |width: "text" }', "field type mismatch"),
                      (start + "{ |width: null }", "expected non-null field")])
    row = "let x: Options = { width: 1, size: 3 }; "
    for test in (
        "if (x.size != null) { console.log(x.width); } console.|log(x.size)",
        "if (x.flag != null) { console.|log(x.size); }",
        "if (x.size != null) { x = new Options { width: 8 }; console.|log(x.size); }",
        "if (x.size == null) { return 0.0; } else { x = new Options { width: 8 }; } console.|log(x.size)",
    ):
        cases.append((row + test, "unsupported log argument"))
    with session(sdk / "bin/naxus-lsp", app, [app], env=dict(os.environ, NAXUS_SDK=str(sdk))) as client:
        assert not client.update(source, opening=True)
        revision = 1
        for statement, error in cases:
            delimiter = "" if statement.endswith("; }") else ";"
            before, after = (IMPORTS + 'class App { run() { console.log("𠮷"); ' + statement +
                             delimiter + ' return 0.0; } }\n').split("|")
            source.write_text(before + after)
            result = invoke(app, sdk, "check", error=error)
            assert invoke(app, sdk, "build", error=error) == result
            location = f"main.nx\n2\n{len(before.splitlines()[-1]) + 1}\n"
            assert location in result, (location, result)
            source.write_text(PROGRAM)
            revision += 1
            issue, = client.update(source, revision, before + after)
            assert error in issue["message"] and issue["range"]["start"] == position(before), issue
            revision += 1
            assert not client.update(source, revision, PROGRAM)
        print(len(cases), "CLI and LSP diagnostic ranges, reasons and recovery OK")


if __name__ == "__main__":
    signal.alarm(90)
    sdk, comparison = (Path(arg).resolve() for arg in sys.argv[1:])
    with TemporaryDirectory() as root:
        app = Path(root).resolve()
        (app / "options.nx").write_text(ROW)
        (app / "other.nx").write_text("struct Other { width: int; }\n")
        (app / "printer.nx").write_text(SERVICE)
        for program, expected in ((PROGRAM, EXPECTED), (CALLER, "42\n0\n3\n5\n")):
            execute(app, sdk, False, program, expected)
            execute(app, comparison, True, program, expected)
        (app / "naxus.toml").write_text(MANIFEST)
        (app / "main.nx").write_text(CALLER.replace("{ width: 9 }", "new Options { width: 9 }"))
        invoke(app, sdk, "check", error="unsupported struct Options")
        (app / "main.nx").write_text(
            IMPORTS + "import { Other } from './other.nx';\n" +
            "class App { pick(x: Options): int { return 1; } pick(x: Other): int { return 2; } "
            "run() { console.log(this.pick({ width: 1 })); return 0.0; } }")
        invoke(app, sdk, "check", error="expected a concrete struct type")
        diagnostics(app, sdk)
