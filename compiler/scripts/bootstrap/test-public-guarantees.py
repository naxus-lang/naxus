"""Author-side guarantees through the real CLI, package manager, editor and LSP."""
import os
from pathlib import Path
from publication_fixture import approve
import runpy
import sys
from tempfile import TemporaryDirectory

fixtures = runpy.run_path(str(Path(__file__).with_name("test-public-conditions.py")))
run, write = fixtures["run"], fixtures["write"]
session, position = fixtures["session"], fixtures["position"]
platform, entry = fixtures["PLATFORM"], fixtures["ENTRY"]
api = "@Available(ApplicationKind.Api)\n"
cli = "@Available(ApplicationKind.Cli)\n"
both = "@Available(ApplicationKind.Cli, ApplicationKind.Api)\n"
every = "@Available(ApplicationKind.Web, ApplicationKind.Api, ApplicationKind.Desktop, ApplicationKind.Cli)\n"
missing, conflict = "missing @Available", "contradictory @Available"
reader = """import { Ticket } from './ticket.nx';
class Reader {
  read(n: int): int { return n; }
  read(s: string): int { let t = new Ticket { value: 99 }; return t.value; }
  make(): int { return this.read("ticket"); }
}
"""


def inputs(top, own="", parent="", body=reader):
    lib, app, output = fixtures["fixture"](top)
    write(lib / "src/main.nx", platform + entry.replace("@Module", parent + "@Module"))
    write(lib / "src/ticket.nx", fixtures["RESTRICTED"].replace("Kind.Cli", "Kind.Api"))
    write(lib / "src/reader.nx", platform + body.replace("class Reader", own + "class Reader"))
    return lib, app, output


def snapshot(path):
    return {p.relative_to(path): (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
            for p in path.rglob("*") if p.is_file()}


def registry(path):
    write(path / ".naxus-registry", "local-guarantees")
    (path / "tickets").mkdir()
    return path


def rejected(sdk, lib, reason, names, via, store, target="reader"):
    path = lib / f"src/{target}.nx"
    source = path.read_text()
    name = target.title()
    prefix = source[:source.index("class " + name) + len("class ")]
    start = position(prefix)
    expected = [str(path), str(start["line"] + 1), str(start["character"] + 1)]
    original = snapshot(store)
    diagnostic = None
    for args in (("check",), ("build",), ("build", "--release"), approve(lib, store),
                 ("editor", path, "diagnostics", 0)):
        result = run(sdk, lib, *args, tool="naxus-editor" if args[0] == "editor" else "naxus", error=reason)
        rows = result.splitlines()[-6:]
        if args[0] == "publish":
            assert rows[0].endswith("/registry/project/src/" + path.name), rows
            rows[0] = str(path)  # The compiler sees the isolated checkout.
        assert rows[:3] == expected and rows[-2:] == ["span", str(len(name))], result
        assert "unavailable " + names + " via " + via in rows[3], result
        if diagnostic is None:
            diagnostic = rows
        assert rows == diagnostic, (args, result)
    assert snapshot(store) == original and not list((store / "tickets").iterdir())
    for mode in ("off", "fresh", "reuse"):
        env = dict(os.environ, NAXUS_DAEMON=mode, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"))
        with session(sdk / "bin/naxus-lsp", lib, env=env) as wire:
            errors = wire.update(path, opening=True)
            span = dict(start=start, end=position(prefix + name))
            assert len(errors) == 1 and errors[0]["range"] == span, (mode, errors)
            assert diagnostic[3] in errors[0]["message"], errors
            # Simulate an unsaved change, then discard the buffer.
            edited = "// 𠮷\n" + source
            errors = wire.update(path, 2, edited)
            assert len(errors) == 1 and errors[0]["range"]["start"] == position("// 𠮷\n" + prefix), errors
            assert wire.update(path, 4, source)[0]["range"] == span
    print(diagnostic[3])


def seven(sdk, top):
    for case, own, parent, reason in [
        ("cli", cli, "", conflict), ("cli-api", both, "", conflict),
        ("parent-cli", "", cli, conflict), ("parent-both", "", both, conflict),
        ("all", every, "", conflict), ("api", api, "", None), ("absent", "", "", missing),
        ("inherited", "", api, None), ("parent-all", "", every, conflict),
    ]:
        root = top / case
        store = registry(root / "registry")
        lib, app, out = inputs(root / "ws", own, parent)
        if reason:
            absent = "Cli" if own in (cli, both) or parent in (cli, both) else "Web, Desktop, Cli"
            rejected(sdk, lib, reason, absent, "/Reader.make -> Reader.read -> ./ticket.nx/Ticket", store)
            assert not out.parent.exists() or not list(out.parent.glob("*.nxi*"))
        else:
            run(sdk, lib, "check")
            assert not out.exists()
            run(sdk, lib, "build")
            text = out.read_text()
            assert "// /Reader\n@Available(Api)\nclass Reader" in text and "Ticket {" not in text
            assert ("// declared " if own else "// inherited ") + "@Available(Api)" in text
            run(sdk, lib, *approve(lib, store))
            assert (store / "tickets/1.0.0/tickets.nxi").read_bytes() == out.read_bytes()
            run(sdk, lib, "build", "--release")
            before = snapshot(out.parents[1])
            assert len([name for name in before if name.suffix == ".o"]) == 2
            # Failed builds cannot change either profile, its object or its recipe.
            inputs(root / "ws", cli)
            rejected(sdk, lib, conflict, "Cli", "/Reader.make -> Reader.read -> ./ticket.nx/Ticket",
                     registry(root / "other"))
            assert before == snapshot(out.parents[1])
            inputs(root / "ws", own, parent)
            run(sdk, lib, "check")
            print(case, "accepted, prior artifacts preserved")


def consumers(sdk, top):
    for source in (False, True):
        root = top / str(source)
        lib, app, out = inputs(root / "ws", api, body=(fixtures["EXTRA"] if source else "") + reader)
        run(sdk, lib, "build")
        store = registry(root / "registry")
        run(sdk, lib, *approve(lib, store))
        target = store / "tickets/1.0.0"
        assert (target / "src").exists() == source
        assert (target / "tickets.nxi.o").exists() != source
        assert (target / "tickets.nxi").read_bytes() == out.read_bytes()
        installed = root / "client"
        fixtures["client"](installed, "1")
        run(sdk, installed, "install", "--registry", store)
        for project, definition in [(app, out), (installed, installed / ".naxus/packages/tickets/1.0.0/tickets.nxi")]:
            main = project / "src/main.nx"
            text = fixtures["APP"].replace("make()", "read(42)")
            write(main, text)
            run(sdk, project, "check", error="unavailable dependency Cli -> tickets/Reader")
            valid = "import { ApiApplication } from '@naxus/app';\n" + text.replace("class App", "@ApiApplication() class App")
            write(main, valid)
            for flags in ([], ["--release"]):
                assert run(sdk, project, "run", *flags) == "42"
            with session(sdk / "bin/naxus-lsp", project, env=dict(os.environ, NAXUS_DAEMON="reuse",
                         NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"))) as wire:
                assert not wire.update(main, opening=True)
                prefix = definition.read_text().split("read(n: int)", 1)[0]
                assert wire.query("definition", main, valid, "r.r|ead(42)") == [dict(
                    uri=definition.as_uri(), range=dict(start=position(prefix), end=position(prefix + "read")))]
                errors = wire.update(main, 2, text)
                assert len(errors) == 1 and "unavailable dependency Cli" in errors[0]["message"], errors
                assert not wire.update(main, 3, valid)
        print("type-wide Api guarantee", "source" if source else "native", "and workspace passed")


def private(sdk, top):
    # An unselected overload on a private receiver does not restrict Reader.
    lib, app, out = inputs(top, body="""import { Helper } from './helper.nx';
class Reader {
  constructor(private helper: Helper) {}
  make(): int { return this.helper.read(42); }
}
""")
    helper = lib / "src/helper.nx"
    write(helper, platform + reader.replace("class Reader", "class Helper"))
    run(sdk, lib, "build")
    assert "@Available(Web, Api, Desktop, Cli)" in out.read_text()
    assert run(sdk, app, "run") == "42"
    file = lib / "src/reader.nx"
    original = file.read_text()
    write(file, original.replace("class Reader", both + "class Reader"))
    write(helper, helper.read_text().replace("class Helper", both + "class Helper"))
    rejected(sdk, lib, conflict, "Cli", "Helper.read -> ./ticket.nx/Ticket", registry(top / "bad"), "helper")
    write(helper, helper.read_text().replace(both, ""))
    write(file, original.replace("read(42)", "make()"))
    run(sdk, lib, "check", error="/Reader.make -> ./helper.nx/Helper.make -> Helper.read -> ./ticket.nx/Ticket")
    write(file, file.read_text().replace("class Reader", api + "class Reader"))
    run(sdk, lib, "check")
    # Constructor injection is a dependency even without a call to Helper.
    write(helper, platform + api + "class Helper { value(): int { return 42; } }")
    write(file, file.read_text().replace("this.helper.make()", "42").replace(api, ""))
    run(sdk, lib, "check", error="missing @Available for public type /Reader")
    run(sdk, lib, "check", error="/Reader.constructor -> ./helper.nx/Helper")
    write(file, file.read_text().replace("class Reader", both + "class Reader"))
    run(sdk, lib, "check", error="unavailable Cli via /Reader.constructor -> ./helper.nx/Helper")
    write(file, file.read_text().replace(both, api))
    run(sdk, lib, "build")
    assert "// inferred @Available(Api)" in out.read_text()
    # No receiver in the output uses Helper. Its own explicit promise still binds it.
    write(file, "import { Helper } from './helper.nx';\nclass Reader { make(): int { return 42; } }")
    write(lib / "src/sub.nx", reader.replace("class Reader", "class Sub"))
    write(helper, platform + "import { Sub } from './sub.nx';\n" + cli + """class Helper {
  constructor(private sub: Sub) {}
  make(): int { return this.sub.make(); }
}
""")
    run(sdk, lib, "check", error="Helper.make -> ./sub.nx/Sub.make -> Sub.read -> ./ticket.nx/Ticket")
    write(helper, helper.read_text().replace(cli, api))
    run(sdk, lib, "build")
    assert "@Available(Web, Api, Desktop, Cli)" in out.read_text()
    assert run(sdk, app, "run") == "42"
    print("private overload selection, transitive calls and constructor dependencies passed")


def routes(sdk, top):
    lib, _, output = inputs(top, body="import { Ticket } from './ticket.nx';\nclass Reader { make(): int { return 42; } }")
    run(sdk, lib, "build")
    assert "@Available(Web, Api, Desktop, Cli)" in output.read_text()
    inputs(top, parent=every, body="class Reader { make(): int { return 42; } }")
    run(sdk, lib, "build")
    assert "// inherited @Available(Web, Api, Desktop, Cli)" in output.read_text()
    inputs(top, both, api)
    run(sdk, lib, "check", error="unavailable Cli via parent module")
    inputs(top, api, both)
    run(sdk, lib, "build")
    assert "\n@Available(Api)\nclass Reader" in output.read_text()
    for tag, reason in [("@Available(ApplicationKind.All)\n", "unknown application kind"),
                        ("", "not allowed on members")]:
        inputs(top, tag, body=reader if tag else reader.replace("  make()", "  " + api + "  make()"))
        run(sdk, lib, "check", error=reason)
    # Old #10 observation fixtures with invalid guarantees must now fail.
    for source in (False, True):
        lib, _, out = fixtures["routes"](top.parent / f"old-{source}", source)
        write(lib / "src/ticket.nx", fixtures["RESTRICTED"])
        path = lib / "src/reader.nx"
        write(path, path.read_text().replace("class Reader", both + "class Reader"))
        run(sdk, lib, "check", error="contradictory @Available")
        assert not out.exists()
    print("unused imports, explicit all kinds, narrowing and rejected metadata passed")


def reexports(sdk, root):
    lib, app, _ = inputs(root, parent=api)
    facade = root / "facade"
    write(root / "naxus.workspace.toml", (root / "naxus.workspace.toml").read_text() + 'facade="facade"\n')
    write(facade / "naxus.toml", 'name="facade"\nversion="1.0.0"\n[dependencies]\ntickets="workspace:tickets"')
    facade_entry = platform + entry.replace("'./reader.nx'", "'tickets'").replace("class Tickets", "class Facade")
    write(facade / "src/main.nx", facade_entry)
    run(sdk, facade, "build")
    out = root / ".naxus/out/facade/debug/facade.nxi"
    assert "// /Reader from tickets\n@Available(Api)" in out.read_text()
    before = snapshot(out.parent)
    write(facade / "src/main.nx", facade_entry.replace("@Module", cli + "@Module"))
    run(sdk, facade, "build", error="incompatible @Available /Reader")
    assert before == snapshot(out.parent)
    # An outer restriction cannot repair a violation or a missing promise at the source.
    write(facade / "src/main.nx", facade_entry.replace("@Module", api + "@Module"))
    for parent, reason in [(both, conflict), ("", missing)]:
        write(lib / "src/main.nx", platform + entry.replace("@Module", parent + "@Module"))
        result = run(sdk, facade, "build", error=reason)
        assert result.startswith(str(lib / "src/reader.nx")) and "Ticket" in result
        assert before == snapshot(out.parent)
    print("re-export cannot erase or repair the original guarantee")


if __name__ == "__main__":
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        seven(sdk, root)
        consumers(sdk, root / "clients")
        private(sdk, root / "private")
        routes(sdk, root / "routes")
        reexports(sdk, root / "forwarded")
