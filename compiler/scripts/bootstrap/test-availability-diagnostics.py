"""Compare the selected use, route and exact range through the real SDK."""
import os
from pathlib import Path
import runpy
import signal
import sys
from tempfile import TemporaryDirectory

support = runpy.run_path(str(Path(__file__).with_name("test-public-conditions.py")))
run, write = support["run"], support["write"]
session, position = support["session"], support["position"]
API = "@Available(ApplicationKind.Api)\n"
TICKET = support["PLATFORM"] + API + "struct Ticket { value: int; }\n"


def compare(sdk, app, cases):
    main = app / "src/main.nx"
    expected = []
    for marked, route in cases:
        text = marked.replace("|", "")
        write(main, text)
        message = None if route is None else "@Available: unavailable dependency Cli -> " + route
        cli = run(sdk, app, "check", error=message).splitlines()
        editor = run(sdk, app, "editor", main, "diagnostics", 0, tool="naxus-editor", error=message)
        if message is None:
            assert not cli and "@Available:" not in editor, (marked, cli, editor)
            expected.append((text, None, None))
            continue
        prefix, token, _ = marked.split("|")
        line, col = prefix.count("\n") + 1, len(prefix.split("\n")[-1]) + 1
        diagnostic = [str(main), str(line), str(col), message]
        if len(token) > 1:
            diagnostic += ["span", str(len(token))]
        assert cli == diagnostic and editor.splitlines()[-len(cli):] == cli, (marked, cli, editor)
        span = dict(start=position(prefix), end=position(prefix + token))
        expected.append((text, message, span))

    # Keep a valid, different version on disk. Each overlay is the exact
    # input previously checked by the CLI, including supplementary scalars.
    saved, message, _ = expected[0]
    assert message is None
    write(main, saved)
    for mode in ("off", "fresh", "reuse"):
        env = dict(os.environ, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"), NAXUS_DAEMON=mode)
        with session(sdk / "bin/naxus-lsp", app, env=env) as wire:
            for version, (text, message, span) in enumerate(expected + [expected[0]], 1):
                errors = wire.update(main, version, text, opening=version == 1)
                if message is None:
                    assert not errors, (mode, version, errors)
                else:
                    issue, = errors
                    assert issue["message"] == message and issue["range"] == span, (mode, text, issue, span)
                    assert issue["severity"] == 1, issue
            assert main.read_text() == saved
    print(app.name, len(expected), "CLI, editor and versioned LSP off/fresh/reuse passed", flush=True)


def local(sdk, app, reverse):
    write(app / "naxus.toml", 'name="shop"\nversion="1"\n')
    write(app / "src/ticket.nx", TICKET)
    write(app / "src/other.nx", "class Other { read(name: string): int { return 42; } }\n")
    methods = ["  read(n: int): int { return n; }",
               "  read(s: string): int { let t = new Ticket { value: 73 }; return t.value; }"]
    if reverse:
        methods.reverse()
    write(app / "src/reader.nx", "import { Ticket } from './ticket.nx';\nclass Reader {\n" +
          "\n".join(methods) + """
  forward(): int { return this.read("x"); }
  nested(n: int): int { return this.forward(); }
}
""")
    head = """import { Reader as Alias } from './reader.nx';
import { Other } from './other.nx';
import { Ticket } from './ticket.nx';
class App {
  constructor(private r: Alias, private other: Other) {}
  run() {
"""
    ok = "    console.log(this.r.read(42));"
    bad = '    console.log(this.r.|read|("x"));'
    other = '    console.log(this.other.read("secret"));'
    indirect = "    console.log(this.r.|forward|());"
    direct = "    let t = new |Ticket| { value: 1 };"
    reader = "./reader.nx/Reader."
    cases = []
    for body, route in [
        ([ok, other], None),
        ([bad, ok, other], reader + "read"),
        ([ok, bad, other], reader + "read"),
        ([bad, bad.replace("|", ""), ok], reader + "read"),
        ([ok, other, '    console.log("𠮷"); ' + bad, ok], reader + "read"),
        ([indirect, bad.replace("|", "")], reader + "forward"),
        ([bad, indirect.replace("|", "")], reader + "read"),
        # The inner call is checked first, but its source token comes second.
        (['    console.log("𠮷"); console.log(this.r.|nested|(this.r.read("x")));'], reader + "nested"),
        (['    console.log(this.r.read(this.r.|read|("x")));'], reader + "read"),
        # Direct uses are registered during loading, before method selection.
        ([indirect, direct.replace("|", "")], reader + "forward"),
        ([direct, indirect.replace("|", "")], "./ticket.nx/Ticket"),
    ]:
        cases.append((head + "\n".join(body) + "\n    return 0.0;\n  }\n}\n", route))
    # Original App.read reproduction. The same string argument is legal
    # on Other, even if it is the last call with the same spelling.
    own = "import { Ticket } from './ticket.nx';\nclass App {\n" + "\n".join(methods) + "\n  run() {\n"
    good = "    console.log(this.read(42));"
    denied = '    console.log(this.|read|("secret"));'
    for body in ([good], [denied, good], [good, denied], [denied, denied.replace("|", ""), good],
                 [other, denied], [denied, other]):
        entry = own
        if other in body:
            entry = "import { Other } from './other.nx';\n" + own.replace(
                "class App {", "class App {\n  constructor(private other: Other) {}")
        cases.append((entry + "\n".join(body) + "\n    return 0.0;\n  }\n}\n",
                      "App.read" if denied in body else None))
    compare(sdk, app, cases)


def reexport(sdk, root):
    # Both aliases denote the same struct. Only the re-export restricts it.
    lib, facade, app = root / "tickets", root / "facade", root / "shop"
    write(root / "naxus.workspace.toml", '[packages]\ntickets="tickets"\nfacade="facade"\nshop="shop"\n')
    write(lib / "naxus.toml", support["VERSION"])
    write(lib / "src/main.nx", """import { Module } from '@naxus/app';
import { Ticket } from './ticket.nx';
@Module({ exports: [Ticket] }) class Tickets {}
""")
    write(lib / "src/ticket.nx", "struct Ticket { value: int; }\n")
    write(facade / "naxus.toml", 'name="facade"\nversion="1.0.0"\n[dependencies]\ntickets="workspace:tickets"\n')
    write(facade / "src/main.nx", support["PLATFORM"] + """import { Module } from '@naxus/app';
import { Ticket as Original } from 'tickets';
@Available(ApplicationKind.Api)
@Module({ exports: [Original] }) class Facade {}
""")
    write(app / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\n'
          'tickets="workspace:tickets"\nfacade="workspace:facade"\n')
    names = ["import { Ticket as Free } from 'tickets';", "import { Ticket as Limited } from 'facade';"]
    cases = []
    for order in (names, names[::-1]):
        for a, b in (("Free", "Free"), ("Free", "|Limited|"), ("|Limited|", "Free")):
            text = "\n".join(order) + "\nclass App {\n  run() {\n" + (
                f'    console.log("𠮷"); let a = new {a} {{ value: 42 }};\n'
                f'    let b = new {b} {{ value: 43 }};\n'
                '    console.log(a.value, b.value);\n    return 0.0;\n  }\n}\n')
            cases.append((text, "facade/Ticket" if "|" in text else None))
    for project in (lib, facade):
        run(sdk, project, "build")
    compare(sdk, app, cases)


def installed(sdk, root):
    # Reuse only the package setup. This checks consumer diagnostics, not
    # definition navigation. The origin and the facade expose no bodies.
    packages = runpy.run_path(str(Path(__file__).with_name("test-resolved-calls.py")))
    app = packages["package"](sdk, root, False)
    origin = app / ".naxus/packages/tickets/1.0.0"
    assert (origin / "tickets.nxi.o").is_file() and not (origin / "src").exists()
    header = """import { Reader as Restricted } from 'facade';
import { Reader as Other } from 'second';
"""
    allowed = """class App {
  constructor(private other: Other) {}
  run() { console.log(this.other.read(42)); return 0.0; }
}
"""
    cases = [(header + allowed, None)]
    for call in ("read(42)", 'read("x")', "forward()"):
        # A public type binds every overload. Injection is checked before
        # App.run and already reports a single character at the type use.
        body = allowed.replace("private other", "private r: |R|estricted, private other")
        body = body.replace("console.log", f"console.log(this.r.{call}); console.log")
        cases.append((header + body, "facade/Reader"))
        valid = "import { ApiApplication } from '@naxus/app';\n" + header + "@ApiApplication()\n" + body
        cases.append((valid.replace("|", ""), None))
    compare(sdk, app, cases)


if __name__ == "__main__":
    signal.alarm(120)
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        for reverse in (False, True):
            local(sdk, root / f"reverse-{reverse}", reverse)
        reexport(sdk, root / "workspace")
        installed(sdk, root / "native")
