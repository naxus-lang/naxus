"""Entry resolution, availability and isolation of narrowed member queries."""
import os
from pathlib import Path
import runpy
import signal
import sys
from tempfile import TemporaryDirectory

nav = runpy.run_path(str(Path(__file__).with_name("test-workspace-navigation.py")))
run, write = nav["run"], nav["support"]["write"]
session, position, Session = nav["session"], nav["position"], nav["Session"]
APP = nav["APP"]
MODES = ("off", "fresh", "reuse")
EXTRA = "import { Unused } from './unused.nx';\n"


def program(kind, alias=False, package="@naxus/app"):
    if kind == "Cli":
        return APP
    name = kind + "Application"
    header = f"import {{ {name}{' as Entry' if alias else ''} }} from '{package}';\n"
    return header + APP.replace("class App", f"@{'Entry' if alias else name}()\nclass App")


def workspace(sdk, root, limit):
    lib, app, api = nav["fixture"](root)
    if limit:
        for file in ("reader", "ticket"):
            path = lib / f"src/{file}.nx"
            write(path, path.read_text().replace("Kind.Cli", "Kind." + limit))
    else:
        write(lib / "src/reader.nx", "class Reader { make(): int { return 42; } }\n")
    write(root / "naxus.workspace.toml", (root / "naxus.workspace.toml").read_text() + 'facade="facade"\n')
    write(root / "facade/naxus.toml", 'name="facade"\nversion="1.0.0"\n')
    write(root / "facade/src/main.nx", """import { Module, ApiApplication as Original } from '@naxus/app';
@Module({ exports: [Original] }) class Facade {}
""")
    write(app / "naxus.toml", (app / "naxus.toml").read_text() + 'facade="workspace:facade"\n')
    write(app / "src/api-application.nx", "@decorator() class ApiApplication {}")
    write(app / "src/unused.nx", "class Unused {")
    run(sdk, lib, "build")
    assert "make(): int;" in api.read_text()
    return app, api


def cases(limit):
    for kind in ("Cli", "Api", "Web", "Desktop"):
        for alias in ((False,) if kind == "Cli" else (False, True)):
            text = program(kind, alias)
            denied = limit and limit != kind
            message = f"unavailable dependency {kind} -> tickets/Reader" if denied else None
            yield text, message, message
            if not denied:
                yield EXTRA + text, "parse", None
    denied = "unavailable dependency Api -> tickets/Reader" if limit == "Cli" else None
    facade = program("Api", True, "facade")
    yield facade, denied, denied
    if not denied:
        yield EXTRA + facade, "parse", None
    custom = program("Api", False, "./api-application.nx")
    if limit == "Api":
        message = "unavailable dependency Cli -> tickets/Reader"
        yield custom, message, message
    for text, message in [
        (APP.replace("class App", "@ApiApplication() class App"), "missing application import ApiApplication"),
        (program("Api", True).replace("@Entry()", "@Entry() @Entry()"), "multiple application decorators"),
        ("import { WebApplication as Other } from '@naxus/app';\n" +
         program("Api", True).replace("@Entry()", "@Other() @Entry()"), "multiple application decorators"),
    ]:
        yield text, message, message


def compare(sdk, app, api, tests):
    main = app / "src/main.nx"
    body = api.read_text()
    for text, error, blocked in tests:
        write(main, text)
        check = run(sdk, app, "check", error=error)
        diagnostic = run(sdk, app, "editor", main, "diagnostics", 0, tool="naxus-editor", error=error)
        assert diagnostic.endswith(check), (check, diagnostic)
        for marker, name in nav["SITES"]:
            result = run(sdk, app, *nav["inspect"](main, text, marker), tool="naxus-editor", error=blocked)
            if blocked:
                assert result == check, (text, result, check)
            else:
                assert result.splitlines() == nav["symbol"](name, api, body), (text, result)

    # Keep the saved entry fixed while switching kinds and declarations in memory.
    saved = tests[0][0]
    write(main, saved)
    for mode in MODES:
        env = dict(os.environ, NAXUS_DAEMON=mode, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"))
        with session(sdk / "bin/naxus-lsp", app, env=env) as wire:
            edits = tests + tests[:1]
            for version, (text, error, blocked) in enumerate(edits, 1):
                extra = app / "src/unused.nx"
                # The server retains an unchanged diagnostic on an unopened
                # dependency. Require a new notification on each transition.
                if error == "parse" and (version == 1 or edits[version - 2][1] != error):
                    wire.diagnostics.pop(extra.as_uri(), None)
                errors = wire.update(main, version, text, opening=version == 1)
                if error == "parse":
                    assert not errors and any("parse" in item["message"] for item in wire.wait(extra, None)), wire.notifications
                elif error:
                    issue, = errors
                    assert error in issue["message"] and issue["severity"] == 1, (mode, text, errors)
                    if "unavailable dependency" in error:
                        prefix = text[:text.rindex("Reader")]
                        assert issue["range"] == dict(start=position(prefix), end=position(prefix + "R")), issue
                else:
                    assert not errors, (mode, text, errors)
                for marker, name in nav["SITES"]:
                    expected = nav["symbol"](name, api, body)
                    prefix = body[:int(expected[5])]
                    span = dict(start=position(prefix), end=position(prefix + name))
                    target = dict(uri=api.as_uri(), range=span)
                    got = wire.query("definition", main, text, marker)
                    hover = wire.query("hover", main, text, marker)
                    if blocked:
                        assert got is None and hover is None, (mode, text, got, hover)
                    else:
                        assert got == [target], (mode, text, got, target)
                        assert hover and hover["contents"] == [dict(language="naxus", value=expected[3])], hover
        assert main.read_text() == saved


def isolation(sdk, app, api):
    main = app / "src/main.nx"
    text = EXTRA + program("Api", True)
    write(main, text)
    server = Session(sdk, "--reuse", "--cli", cwd=app)
    try:
        args = nav["inspect"](main, text, "r.m|ake")
        first = server.run(*args)
        assert first[0] == 0 and str(api).encode() in first[1], first
        reads = int(server.misses)
        assert reads > 2 and int(server.hits) == 0
        assert server.run(*args) == first and (int(server.hits), int(server.misses)) == (reads, 0)
        for request in [("check",), ("editor", main, "diagnostics", 0), ("build",)]:
            status, data = server.run(*request)
            assert status == 1 and b"parse" in data, (request, status, data)
        write(app / "src/unused.nx", "class Unused {}")
        assert server.run("check") == (0, b"")
        assert int(server.hits) + int(server.misses) == reads + 1
        assert server.run(*args) == first
        print("partial / full reads", reads, reads + 1)
    finally:
        server.close()


def local(sdk, app):
    source = app / "src/reader.nx"
    main = app / "src/main.nx"
    write(app / "naxus.toml", 'name="local"\nversion="1"\n')
    write(app / "src/unused.nx", "class Unused {")
    header = nav["support"]["PLATFORM"] + "@Available(ApplicationKind.Api)\n"
    body = "class Reader { make(): int { return 42; } }"
    write(source, header + body)
    allowed = program("Api", True).replace("'tickets'", "'./reader.nx'")
    denied = APP.replace("'tickets'", "'./reader.nx'")
    message = "unavailable dependency Cli -> ./reader.nx/Reader"
    tests = [(allowed, None, None), (EXTRA + allowed, "parse", None), (denied, message, message)]
    compare(sdk, app, source, tests)
    # The same bound can come from the receiver's constructor.
    write(app / "src/helper.nx", header + "class Helper {}")
    write(source, "import { Helper } from './helper.nx';\n" +
          body.replace("make()", "constructor(private helper: Helper) {} make()"))
    compare(sdk, app, source, tests)
    write(source, EXTRA + source.read_text())
    compare(sdk, app, source, [(allowed, "parse", None)])

    # A second overload requires one expansion and ordinary call selection,
    # including on the entry whose decorator is imported under an alias.
    overload = runpy.run_path(str(Path(__file__).with_name("test-overload-navigation.py")))
    order = (overload["INT"], overload["STRING"])
    write(source, header + overload["reader"](order))
    text = allowed.replace("console.log(this.r.make());", 'console.log(this.r.read(42)); console.log(this.r.read("x"));')
    write(main, text)
    run(sdk, app, "check")
    for mode in MODES:
        with session(sdk / "bin/naxus-lsp", app, env=dict(os.environ, NAXUS_DAEMON=mode)) as wire:
            assert not wire.update(main, opening=True)
            for argument, param in zip(("42", '"x"'), order):
                overload["expect"](sdk, wire, main, text, source, "r", argument, [param])
    print("local restrictions and decorated overload selection passed")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    signal.alarm(180)
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as folder:
        for limit in ("", "Api", "Cli"):
            app, api = workspace(sdk, Path(folder).resolve() / (limit or "all"), limit)
            tests = list(cases(limit))
            compare(sdk, app, api, tests)
            if limit == "Api":
                isolation(sdk, app, api)
            print(limit or "all", len(tests), "entry checks, editor and LSP", *MODES, flush=True)
        local(sdk, Path(folder).resolve() / "local")
