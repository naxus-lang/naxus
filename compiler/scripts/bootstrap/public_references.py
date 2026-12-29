"""Observe one Reader through generation, overload selection and physical navigation."""
from contextlib import closing
from itertools import count
import os
from pathlib import Path
import runpy
import subprocess

HERE = Path(__file__).resolve().parent
overloads = runpy.run_path(str(HERE / "test-overload-navigation.py"))
guarantees = runpy.run_path(str(HERE / "test-public-guarantees.py"))
nav = overloads["nav"]
run, write = nav["run"], nav["support"]["write"]
inspect, position = nav["inspect"], nav["position"]

# One physical export in two sections, plus an unrelated class of the same name.
ROUTES = {"r": ("Root", "tickets"), "s": ("Limited", "facade"), "l": ("Local", "./reader.nx")}
METHODS = {
    "read(42)": ("read(n: int)", "return n;", "42"),
    "read(true)": ("read(flag: boolean)", "let t = new Ticket { value: 73 }; return t.value;", "73"),
    "forward()": ("forward()", "return this.read(true);", "73"),
}


def reader(reverse):
    methods = list(METHODS.values())
    if reverse:
        methods[0], methods[1] = methods[1], methods[0]
    return """import { Ticket } from './ticket.nx';
class Reader {
  note(): string { return "𠮷"; } """ + " ".join(
        f"{signature}: int {{ {body} }}" for signature, body, _ in methods) + "\n}\n"


def program(reverse, fields="rsl", api=False, calls=METHODS):
    imports = [f"import {{ Reader as {ty} }} from '{path}';"
               for field, (ty, path) in ROUTES.items() if field in fields]
    args = [f"private {field}: {ROUTES[field][0]}" for field in fields]
    sites = [(field, call) for field in fields for call in calls]
    if reverse:
        imports.reverse()
        sites.reverse()
    body = " ".join(f"console.log(this.{field}.{call});" for field, call in sites)
    imports.append("import { Relay } from './relay.nx';")
    args.append("private relay: Relay")
    body += " console.log(this.relay.total());"
    if api:
        imports += ["import { ApiApplication } from '@naxus/app';", "@ApiApplication()"]
    text = "\n".join(imports) + "\nclass App {\n  constructor(" + ", ".join(args) + ") {}\n" + (
        '  run() { let label = "𠮷"; ' + body + " return 0.0; }\n}\n")
    return text, sites


def workspace(root, reverse):
    lib, app, api = nav["support"]["routes"](root, False)
    write(lib / "src/reader.nx", reader(reverse))
    manifest = root / "naxus.workspace.toml"
    write(manifest, manifest.read_text() + 'facade="facade"\n')
    facade = root / "facade"
    write(facade / "naxus.toml", 'name="facade"\nversion="1.0.0"\n[dependencies]\ntickets="workspace:tickets"\n')
    write(facade / "src/main.nx", """import { Module } from '@naxus/app';
import { Reader as Original } from 'tickets/catalog';
@Module({ exports: [Original] }) class Facade {}
""")
    write(app / "naxus.toml", (app / "naxus.toml").read_text() + 'facade="workspace:facade"\n')
    return lib, facade, app, api


def consumer(app, reverse):
    write(app / "src/reader.nx", reader(reverse))
    write(app / "src/ticket.nx", nav["support"]["RESTRICTED"])
    # Keep the same scalar caller in the aliased and unaliased graphs.
    write(app / "src/relay.nx", """import { Reader } from 'tickets';
class Relay {
  constructor(private r: Reader) {}
  total(): int { return this.r.read(42) + this.r.read(true); }
}
""")


def definitions(path, reverse):
    # Both the workspace and the installed pair must preserve the route.
    facade = path.parents[2] / "facade" / path.parent.name / "facade.nxi"
    for file, route, bound in [(path, "/Reader", "Api, Cli"), (path, "/catalog/Reader", "Cli"),
                               (facade, "/Reader from tickets/catalog", "Cli")]:
        text = file.read_text()
        head = f"// {route}\n@Available({bound})\nclass Reader {{\n"
        assert text.count(head) == 1, text
        section, origins = text.split(head)[1].split("}\n", 1)
        assert origins.startswith(f"// declared none\n// inherited @Available({bound})\n"), origins
        rows = ["  read(n: int): int; // @Available(Web, Api, Desktop, Cli)",
                "  read(flag: boolean): int; // @Available(Api, Cli)"]
        if reverse:
            rows.reverse()
        assert section.splitlines() == ["  note(): string; // @Available(Web, Api, Desktop, Cli)",
                                        *rows, "  forward(): int; // @Available(Api, Cli)"], section


def observe_calls(source):
    # Extend the existing disposable Naxus probe. Observe the checker records
    # before diagnostics, including the actual use-site binding and mask.
    path = source / "semantic/effects/application-limits.nx"
    original = path.read_text()
    entry = "diagnose(g: SourceGraph): boolean {"
    assert original.count(entry) == 1
    path.write_text(original.replace(entry, entry + """
    for (let k = 0; k < g.callCount(); k = k + 1) {
      let call = g.call(k);
      if (call.file == 0) { if (call.method >= 0) { if (call.binding >= 0) {
        let f = g.declaration(call.receiver).file;
        if (g.spelling(call.receiver) == "Reader") {
          let node = g.nodeAt(f, call.method);
          let param = g.nodeAt(f, node.left).left;
          let arg = "-";
          if (param >= 0) { arg = g.wordAt(f, g.nodeAt(f, param).right); }
          let edge = g.edge(call.binding);
          let target = g.path(f);
          let offset = g.tokenAt(f, node.token).start;
          if (edge.definition != "") {
            target = edge.definition;
            offset = g.memberOffset(f, call.method, call.binding);
          }
          console.log("selected", g.callToken(k).start, g.callToken(k).end, edge.path,
            g.wordAt(f, call.method), arg, g.methodLimit(f, call.method), this.selected(g, k), target, offset);
        }
      } } }
    }
    """))


def trace(sdk, probe, app, expected, *args):
    p = subprocess.run([probe, *args], cwd=app, env=dict(os.environ, NAXUS_SDK=str(sdk)),
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
    assert p.returncode == 0, p
    rows = p.stdout.splitlines()
    actual = [rows[i + 1:i + 10] for i, token in enumerate(rows) if token == "selected"]
    assert sorted(actual) == sorted(expected), (args, actual, expected)


def references(sdk, wire, daemon, main, text, sites, target, overlay=()):
    selected = []
    for field, call in sites:
        path = main.with_name("reader.nx") if field == "l" else target
        body = (overlay[1] if overlay and path == overlay[0] else path).read_text()
        if path.suffix == ".nxi":
            section = body.index("// " + overloads["ROUTES"][field] + "\n")
            end = body.index("}\n", section)
        else:
            section, end = 0, len(body)
        signature = METHODS[call][0] + ": int"
        name = signature.split("(")[0]
        start = body.index(signature, section, end)
        prefix = body[:start]
        marker = f"{field}.{call[0]}|{call[1:]}"
        params = [signature.split("(")[1].split(")")[0]] if name == "read" else []
        expected = ["symbol", "method", name, "Reader." + signature, str(path), str(start),
                    str(len(params)), *params]
        args = inspect(main, text, marker, overlay)
        got = run(sdk, main.parents[1], *args, tool="naxus-editor").splitlines()
        assert got == expected, (marker, got, expected)
        first = daemon.run(*args)
        assert first[0] == 0 and first[1].decode().splitlines() == expected, (marker, first, expected)
        assert daemon.run(*args) == first and int(daemon.misses) == 0 and int(daemon.hits) > 0
        span = dict(start=position(prefix), end=position(prefix + name))
        locations = wire.query("definition", main, text, marker)
        assert locations == [dict(uri=path.as_uri(), range=span)], (marker, locations, path, span)
        hover = wire.query("hover", main, text, marker)
        assert hover["contents"] == [dict(language="naxus", value=expected[3])], (marker, hover)
        offset = text.index(f"this.{field}.{call}") + len(f"this.{field}.")
        arg = params[0].split(":")[0] if params else "-"
        # 15 = all kinds, 10 = Api and Cli, 8 = Cli.
        inferred = "15" if arg == "n" else ("8" if field == "l" else "10")
        effective = {"r": "10", "s": "8", "l": inferred}[field]
        selected.append([str(offset), str(offset + len(name)), ROUTES[field][1], name, arg,
                         inferred, effective, str(path), str(start)])
    return selected


def diagnostics(sdk, app, main, wire, versions, reverse, overlay):
    # An Api can call both overloads on the root. The re-export restricts
    # the type at injection. Local methods instead fail at the first bad use.
    saved = main.read_text()
    for fields, calls, marker, token, route in [
        ("r", METHODS, None, None, None),
        ("rl", ["read(42)"], None, None, None),
        ("rsl", METHODS, "s: Limited", "L", "facade/Reader"),
        ("rl", ["read(42)", "read(true)"], "l.read(true)", "read", "./reader.nx/Reader.read"),
        ("rl", ["read(42)", "forward()"], "l.forward()", "forward", "./reader.nx/Reader.forward"),
    ]:
        text, _ = program(reverse, fields, True, calls)
        message = "@Available: unavailable dependency Api -> " + route if route else None
        write(main, text)
        lines = run(sdk, app, "check", error=message).splitlines()
        editor = run(sdk, app, "editor", main, "diagnostics", 0, *overlay, tool="naxus-editor", error=message)
        write(main, saved)
        issues = wire.update(main, next(versions), text)
        if not route:
            assert not lines and not issues and "@Available:" not in editor
            continue
        prefix = text[:text.index(marker) + marker.index(token)]
        expected = [str(main), str(prefix.count("\n") + 1), str(len(prefix.split("\n")[-1]) + 1), message]
        if len(token) > 1:
            expected += ["span", str(len(token))]
        assert lines == expected and editor.splitlines()[-len(lines):] == expected, (lines, editor, expected)
        issue, = issues
        span = dict(start=position(prefix), end=position(prefix + token))
        assert issue["range"] == span and issue["message"] == message and issue["severity"] == 1, issue
    assert not wire.update(main, next(versions), saved)


def incomplete(sdk, wire, versions, main, text, api, order):
    # Without the argument the signature is undecided, but the import
    # must still identify the right section in the original package.
    params = ["n: int", "flag: boolean"]
    if order:
        params.reverse()
    for field in ("r", "s"):
        partial = text.replace(f"{field}.read(true)", f"{field}.read()")
        overlay = main.parents[1] / "partial"
        write(overlay, partial)
        assert wire.update(main, next(versions), partial)
        overloads["expect"](sdk, wire, main, partial, api, field, "", params, (main, overlay))
        assert not wire.update(main, next(versions), text)


def exercise(sdk, probe, app, api, reverse, order, workspace_build=None):
    main = app / "src/main.nx"
    text, sites = program(reverse)
    write(main, text)
    env = dict(os.environ, NAXUS_DAEMON="reuse", NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"))
    with nav["session"](sdk / "bin/naxus-lsp", app, env=env) as wire, closing(
            nav["Session"](sdk, "--reuse", "--cli", cwd=app)) as daemon:
        assert not wire.update(main, opening=True), wire.notifications
        versions = count(2)

        def check(stage, path, overlay=()):
            selected = references(sdk, wire, daemon, main, text, sites, path, overlay)
            trace(sdk, probe, app, selected, "editor", main, "diagnostics", "0", *overlay)
            if not overlay:
                trace(sdk, probe, app, selected, "check")
            diagnostics(sdk, app, main, wire, versions, reverse, overlay)
            print(stage, "reversed calls", reverse, "verified", len(sites), "references in", path.name)

        if workspace_build:
            lib, facade = workspace_build
            source = lib / "src/reader.nx"
            original = source.read_text()
            assert not api.exists()
            check("implementation", source)
            run(sdk, lib, "build")
            run(sdk, facade, "build")
            definitions(api, order)
            check("built", api)
            incomplete(sdk, wire, versions, main, text, api, order)
            before = api.read_bytes()
            edit = app / "unsaved"
            write(edit, reader(not order))
            assert not wire.update(source, 1, edit.read_text(), opening=True)
            check("unsaved", source, (source, edit))
            assert source.read_text() == original and api.read_bytes() == before
            assert not wire.update(source, None)
            check("discarded", api)
            write(source, edit.read_text())
            check("stale", source)
            assert api.read_bytes() == before
            run(sdk, lib, "build")
            run(sdk, facade, "build")
            definitions(api, not order)
            assert api.read_bytes() != before
            check("regenerated", api)
        else:
            check("installed", api)

        expected = [METHODS[call][2] for _, call in sites] + ["115"]
        assert run(sdk, app, "run").splitlines() == expected
        write(main, text + "\n")
        log = run(sdk, app, "build", "--explain-cache")
        assert "syntax reused " in log and "syntax reused 0 " not in log and "IR cache miss" in log, log
        hit = run(sdk, app, "build", "--explain-cache")
        assert "impact none" in hit and "IR cache hit" in hit, hit
        assert run(sdk, app, "run").splitlines() == expected
        assert not wire.update(main, next(versions), main.read_text())
        text = main.read_text()
        check("restored", api)
        incomplete(sdk, wire, versions, main, text, api, not order)


def restored_caller(sdk, app):
    # FrontEnd skips the persistent semantic store for scoped names. Keep
    # Relay and both calls, but load only the unaliased root for this check.
    main = app / "src/main.nx"
    saved = main.read_text()
    text = """import { Relay } from './relay.nx';
class App {
  constructor(private relay: Relay) {}
  run() { console.log(this.relay.total()); return 0.0; }
}
"""
    write(main, text)
    assert run(sdk, app, "run") == "115"
    write(main, text + "\n")
    log = run(sdk, app, "build", "--explain-cache")
    assert "semantic receivers reused 1 stored 1" in log, log
    assert run(sdk, app, "run") == "115"
    write(main, saved)


def verify(sdk, top, probe):
    for order in (False, True):
        for reverse in (False, True):
            root = top / f"{order}-{reverse}"
            lib, facade, app, api = workspace(root / "ws", order)
            consumer(app, order)
            if not reverse:
                # Remove only the root promise. The narrower submodule
                # cannot supply a guarantee for the other public route.
                entry = lib / "src/main.nx"
                original = entry.read_text()
                write(entry, original.replace("@Available(ApplicationKind.Api, ApplicationKind.Cli)\n", ""))
                guarantees["rejected"](sdk, lib, "missing @Available for public type /Reader", "Web, Desktop",
                                       "/Reader.forward -> Reader.read -> ./ticket.nx/Ticket",
                                       guarantees["registry"](root / "rejected"))
                assert not api.exists()
                write(entry, original)
            exercise(sdk, probe, app, api, reverse, order, (lib, facade))
            if not reverse:
                restored_caller(sdk, app)
            installed, target = overloads["native"](sdk, root / "native", lib, api)
            assert not (installed / ".naxus/packages/facade/1.0.0/src").exists()
            consumer(installed, order)
            definitions(target, not order)
            exercise(sdk, probe, installed, target, reverse, order)
