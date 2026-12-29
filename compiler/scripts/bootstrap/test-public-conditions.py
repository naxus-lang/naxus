"""Compare propagated public contracts through actual SDK and editor requests."""
from hashlib import sha256
import os
from pathlib import Path
from publication_fixture import approve
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
Session = runpy.run_path(str(HERE / "test-daemon.py"))["Session"]
sys.path.insert(0, str(HERE.parents[2] / "tools/lsp/scripts"))
from lsp_client import session, position


APP = """import { Reader } from 'tickets';
class App {
  constructor(private r: Reader) {}
  run() { console.log(this.r.make()); return 0.0; }
}
"""
ENTRY = """import { Module } from '@naxus/app';
import { Reader } from './reader.nx';
@Module({ exports: [Reader] }) class Tickets {}
"""
PLATFORM = "import { Available, ApplicationKind } from '@naxus/platform';\n"
RESTRICTED = PLATFORM + "@Available(ApplicationKind.Cli) struct Ticket { value: int; }\n"
DIRECT = "let t = new Ticket { value: 42 }; return t.value;"
EXTRA = "import { Get } from '@naxus/http';\n"
VERSION = 'name="tickets"\nversion="1.0.0"\n'


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def run(sdk, project, *args, tool="naxus", error=None):
    result = subprocess.run([sdk / "bin" / tool, *map(str, args)], cwd=project,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
    assert result.returncode == int(error is not None), (project, args, result)
    if error:
        assert error in result.stdout, (error, result)
    return result.stdout.strip()


def client(app, version, text=APP):
    write(app / "naxus.toml", f'name="shop"\nversion="1"\n[dependencies]\ntickets="{version}"\n')
    write(app / "src/main.nx", text)


def fixture(root, direct=False, source=False):
    lib, app = root / "tickets", root / "shop"
    write(root / "naxus.workspace.toml", '[packages]\ntickets="tickets"\nshop="shop"\n')
    write(lib / "naxus.toml", VERSION)
    write(lib / "src/main.nx", ENTRY)
    write(lib / "src/ticket.nx", RESTRICTED)
    make = DIRECT if direct else "return this.build();"
    write(lib / "src/reader.nx", (EXTRA if source else "") + PLATFORM + f"""import {{ Ticket }} from './ticket.nx';
@Available(ApplicationKind.Cli)
class Reader {{
  make(): int {{ {make} }}
  build(): int {{ {DIRECT} }}
}}
""")
    client(app, "workspace:tickets")
    return lib, app, root / ".naxus/out/tickets/debug/tickets.nxi"


def locations(sdk, app, target, modes):
    main = app / "src/main.nx"
    text = main.read_text()
    for marker in ("Reader", "make"):
        response = run(sdk, app, "editor", main, "inspect", text.index(marker) + 1, tool="naxus-editor")
        assert response.splitlines()[4:6] == [str(target), str(target.read_text().index(marker, target.read_text().index("class Reader")))], response
    for mode in modes:
        env = dict(os.environ, NAXUS_DAEMON=mode, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"))
        with session(sdk / "bin/naxus-lsp", app, env=env) as wire:
            assert not wire.update(main, opening=True)
            for key in ("Reader", "make"):
                marker = key[0] + "|" + key[1:]
                prefix = target.read_text()[:target.read_text().index(key, target.read_text().index("class Reader"))]
                expected = dict(uri=target.as_uri(), range=dict(start=position(prefix), end=position(prefix + key)))
                result = wire.query("definition", main, text, marker)
                assert result == [expected], (mode, key, result, expected)


def mirror(lib, api, store, mutation=False):
    # Keep the mirror's ordinary package record valid. This isolates the
    # semantic comparison from earlier input-pair and lock checks.
    dep = store / "tickets/1.0.0"
    shutil.copytree(lib / "src", dep / "src")
    shutil.copy(lib / "naxus.toml", dep)
    old = new = api.read_bytes()
    if mutation:
        new = old.replace(b"make(): int; // @Available(Cli)", b"make(): int; // @Available(Api)")
        new = new.replace(b"make(): int; // @Available(Api, Cli)", b"make(): int; // @Available(Api)")
        assert old != new
    (dep / "tickets.nxi").write_bytes(new)
    record = api.with_suffix(".nxi.inputs").read_text()
    (dep / "tickets.nxi.inputs").write_text(record.replace(sha256(old).hexdigest(), sha256(new).hexdigest()))


def shipped(sdk, root, lib, api, source):
    app, store = root / "consumer", root / "registry"
    client(app, "1")
    if source:
        mirror(lib, api, store)
        run(sdk, app, "install", "--from", store)
    else:
        write(store / ".naxus-registry", "availability-test")
        (store / "tickets").mkdir()
        run(sdk, lib, *approve(lib, store))
        run(sdk, app, "install", "--registry", store)
    dep = app / ".naxus/packages/tickets/1.0.0"
    assert (dep / "src").exists() == source
    assert (dep / "tickets.nxi.o").exists() != source
    target = dep / "tickets.nxi"
    assert target.read_bytes() == api.read_bytes()
    for flags in ([], ["--release"]):
        assert run(sdk, app, "run", *flags) == "42"
    locations(sdk, app, target, ["off", "fresh", "reuse"])
    main = app / "src/main.nx"
    write(main, "import { ApiApplication } from '@naxus/app';\n" +
          APP.replace("class App", "@ApiApplication() class App"))
    for cmd in ("check", "build"):
        if "/catalog/Reader" in api.read_text():
            # The root now promises both Api and Cli. The nested route narrows it.
            run(sdk, app, cmd)
            main.write_text(main.read_text().replace("'tickets'", "'tickets/catalog'"))
            run(sdk, app, cmd, error="unavailable dependency Api -> tickets/catalog/Reader")
            main.write_text(main.read_text().replace("'tickets/catalog'", "'tickets'"))
        else:
            run(sdk, app, cmd, error="unavailable dependency Api -> tickets/Reader")
    rejected = root / "rejected"
    client(rejected, "1")
    if source:
        bad = root / "changed-contract"
        mirror(lib, api, bad, True)
        run(sdk, rejected, "install", "--from", bad)
        for action in ("check", "build"):
            run(sdk, rejected, action, error="NX2613 public definition mismatch")
        run(sdk, rejected, "editor", rejected / "src/main.nx", "inspect", APP.index("make") + 1,
            tool="naxus-editor", error="NX2613 public definition mismatch")
    else:
        # A modified native interface must fail against the object's companion.
        path = store / "tickets/1.0.0/tickets.nxi"
        path.chmod(0o600)
        original = path.read_text()
        changed = original.replace("make(): int; // @Available(Cli)", "make(): int; // @Available(Api)")
        changed = changed.replace("make(): int; // @Available(Api, Cli)", "make(): int; // @Available(Api)")
        assert original != changed
        path.write_text(changed)
        run(sdk, rejected, "install", "--registry", store, error="public definition mismatch")


def partial(sdk, lib, app, api):
    main = app / "src/main.nx"
    unused = app / "src/unused.nx"
    write(unused, "class Unused {")
    text = "import { Unused } from './unused.nx';\n" + APP
    write(main, text)
    reader = lib / "src/reader.nx"
    overlay = app / "unsaved"
    write(overlay, reader.read_text().replace("return this.build();", "return 42;"))
    inspect = ("editor", main, "inspect", text.index("make") + 1)
    daemon = Session(sdk, "--reuse", "--cli", cwd=app)
    try:
        for args, expected in [((), api), ((reader, overlay), reader), ((), api)]:
            code, result = daemon.run(*inspect, *args)
            assert code == 0 and str(expected).encode() in result, result
        code, result = daemon.run("check")
        assert code == 1 and b"parse" in result, (code, result)
        write(unused, "class Unused {}\n")
        assert daemon.run("check") == (0, b"")
        assert daemon.run("check") == (0, b"")
        assert int(daemon.misses) == 0 and int(daemon.hits) > 0
        write(unused, "class Unused { value(): int { return 7; } }\n")
        assert daemon.run("check") == (0, b"")
        assert int(daemon.misses) == 1 and int(daemon.hits) > 0, (daemon.hits, daemon.misses)
    finally:
        daemon.close()
    write(main, APP)


def routes(root, source):
    lib, app, api = fixture(root)
    write(lib / 'src/ticket.nx', RESTRICTED.replace("Kind.Cli", "Kind.Api, ApplicationKind.Cli"))
    write(lib / 'src/main.nx', PLATFORM + """import { Module } from '@naxus/app';
import { Reader } from './reader.nx';
import { Catalog } from './catalog.nx';
@Available(ApplicationKind.Api, ApplicationKind.Cli)
@Module({ exports: [Reader, Catalog] }) class Tickets {}
""")
    write(lib / 'src/catalog.nx', PLATFORM + """import { Module } from '@naxus/app';
import { Reader } from './reader.nx';
@Available(ApplicationKind.Cli)
@Module({ path: 'catalog', exports: [Reader] }) class Catalog {}
""")
    write(lib / 'src/reader.nx', (EXTRA if source else '') + PLATFORM + """import { Ticket } from './ticket.nx';
class Reader {
  read(n: int): int { return n; }
  read(flag: boolean): int { let t = new Ticket { value: 42 }; return t.value; }
  make(): int { return this.build(); }
  build(): int { return this.read(true); }
}
""")
    return lib, app, api


def origins(sdk, top, source):
    lib, app, api = routes(top / "ws", source)
    run(sdk, lib, "build")
    body = api.read_text()
    assert body.count("// declared none\n") == 2 and "// declared @Available" not in body, body
    assert body.count("\n@Available(Api, Cli)\nclass Reader") == 1, body
    assert body.count("\n@Available(Cli)\nclass Reader") == 1, body
    assert body.count("// inherited @Available(Api, Cli)") == 1, body
    assert body.count("// inherited @Available(Cli)") == 1, body
    assert body.count("read(n: int): int; // @Available(Web, Api, Desktop, Cli)\n") == 2, body
    for signature in ("read(flag: boolean)", "build()", "make()"):
        assert body.count(signature + ": int; // @Available(Api, Cli)") == 2, body
    shipped(sdk, top, lib, api, source)
    other = top / "consumer"
    for project, target in [(app, api), (other, other / ".naxus/packages/tickets/1.0.0/tickets.nxi")]:
        main = project / "src/main.nx"
        names = ["import { Reader as First } from 'tickets';", "import { Reader as Second } from 'tickets/catalog';"]
        for order in (names, names[::-1]):
            code = "\n".join(order) + """
class App {
  constructor(private r: First, private other: Second) {}
  run() { console.log(this.r.read(42)); console.log(this.other.read(true)); return 0.0; }
}
"""
            write(main, code)
            assert run(sdk, project, "run").splitlines() == ["42", "42"]
            for call, path, line in [("r.read(42", "/Reader", "read(n: int)"),
                                     ("other.read(true", "/catalog/Reader", "read(flag: boolean)")]:
                offset = code.index(call) + call.index(".") + 2
                answer = run(sdk, project, "editor", main, "inspect", offset, tool="naxus-editor")
                expected = body.index(line, body.index("// " + path))
                assert answer.splitlines()[4:6] == [str(target), str(expected)], (answer, expected)
        # The same overload is callable on one route and excluded on the other.
        api_app = "import { ApiApplication } from '@naxus/app';\n" + APP.replace(
            "class App", "@ApiApplication() class App").replace("make()", "read(42)")
        write(main, api_app)
        assert run(sdk, project, "run") == "42"
        write(main, api_app.replace("'tickets'", "'tickets/catalog'"))
        run(sdk, project, "check", error="unavailable dependency Api")
    print("verified declared, inherited and inferred bounds on both routes", "source" if source else "native")


def incremental(sdk, root):
    lib, app, api = fixture(root)
    write(lib / "src/other.nx", "class Other { value(): int { return 7; } }\n")
    write(lib / "src/main.nx", "import { Other } from './other.nx';\n" + ENTRY.replace("[Reader]", "[Reader, Other]"))
    write(app / "src/main.nx", "import { Other } from 'tickets';\n" + APP.replace(
        "private r: Reader", "private r: Reader, private other: Other").replace(
        "return 0.0;", "console.log(this.other.value()); return 0.0;"))
    run(sdk, lib, "build")
    ticket = lib / "src/ticket.nx"
    initial = run(sdk, app, "build", "--explain-cache")
    assert "impact full" in initial and "semantic receivers reused 0 stored 1" in initial, initial
    write(ticket, RESTRICTED.replace("Kind.Cli", "Kind.Api, ApplicationKind.Cli"))
    changed = run(sdk, app, "build", "--explain-cache")
    assert "semantic receivers reused 1 stored 1" in changed and "parsed 1" in changed, changed
    assert {line.split(" ", 2)[2] for line in changed.splitlines() if line.startswith("impact ")} == {
        str(p) for p in (app / "src/main.nx", lib / "src/main.nx", lib / "src/reader.nx", ticket)
    }, changed
    locations(sdk, app, lib / "src/reader.nx", [])
    write(ticket, RESTRICTED.replace("Kind.Cli", "Kind.Api"))
    run(sdk, app, "build", error="contradictory @Available for /Reader")
    write(ticket, RESTRICTED)
    locations(sdk, app, api, [])
    assert run(sdk, app, "run").splitlines() == ["42", "7"]
    print("verified dependency edit and unaffected receiver reuse", initial, changed, sep="\n")


def exercise(sdk, top):
    reference = None
    for case in ("direct", "indirect", "source"):
        root = top / case
        lib, app, api = fixture(root / "ws", case == "direct", case == "source")
        reader = lib / "src/reader.nx"
        locations(sdk, app, reader, [])
        run(sdk, lib, "check")
        assert not api.exists()
        run(sdk, lib, "build")
        assert api.read_text().count("// @Available(Cli)") == 2, api.read_text()
        if reference is None:
            reference = api.read_bytes()
        assert api.read_bytes() == reference
        assert run(sdk, app, "run") == "42"
        locations(sdk, app, api, ["off", "fresh", "reuse"])
        if case != "direct":
            partial(sdk, lib, app, api)
            shipped(sdk, root, lib, api, case == "source")
        print("verified", case, "and workspace locations")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        sdk, root = Path(sys.argv[1]).resolve(), Path(folder).resolve()
        exercise(sdk, root)
        incremental(sdk, root / "incremental")
        for source in (False, True):
            origins(sdk, root / f"routes-{source}", source)
