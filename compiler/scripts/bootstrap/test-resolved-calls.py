"""Real compiler and stdio LSP, including re-exported signature-only packages."""
from hashlib import sha256
import os
from pathlib import Path
from publication_fixture import approve
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools/lsp/scripts"))
from lsp_client import session, position


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")


def run(sdk, cwd, *args, status=0):
    result = subprocess.run([sdk / "bin/naxus", *args], cwd=cwd, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    assert result.returncode == status, (args, result.stdout)
    return result.stdout.strip()


def package(sdk, root, reverse):
    registry = root / "registry"
    write(registry / ".naxus-registry", "reference-test")
    methods = ["  read(n: int): int { return n; }",
               "  read(s: string): int { let t = new Ticket { value: 73 }; return t.value; }"]
    lib = root / "tickets"
    write(lib / "naxus.toml", 'name="tickets"\nversion="1.0.0"')
    write(lib / "src/main.nx", """import { Module } from '@naxus/app';
import { Reader } from './reader.nx';
@Module({ exports: [Reader] }) class Tickets {}""")
    write(lib / "src/ticket.nx", """import { Available, ApplicationKind } from '@naxus/platform';
@Available(ApplicationKind.Api) struct Ticket { value: int; }""")
    if reverse:
        methods.reverse()
    write(lib / "src/reader.nx", "import { Ticket } from './ticket.nx';\n"
          "import { Available, ApplicationKind } from '@naxus/platform';\n"
          "@Available(ApplicationKind.Api)\nclass Reader {\n" +
          "\n".join(methods) + '\n  forward(): int { return this.read("a"); }\n}')
    # Identical public type name in a second installed unit.
    second = root / "second"
    write(second / "naxus.toml", 'name="second"\nversion="1.0.0"')
    write(second / "src/main.nx", (lib / "src/main.nx").read_text())
    write(second / "src/reader.nx", "class Reader { read(n: int): int { return n + 1; } }")
    for name in ("tickets", "facade", "second"):
        (registry / name).mkdir(parents=True)
        project = root / name
        if name == "facade":
            write(project / "naxus.toml", 'name="facade"\nversion="1.0.0"\n[dependencies]\ntickets="1"')
            write(project / "src/main.nx", """import { Module } from '@naxus/app';
import { Reader as Source } from 'tickets';
@Module({ exports: [Source] }) class Facade {}""")
            run(sdk, project, "install", "--registry", registry)
        run(sdk, project, "build")
        run(sdk, project, *approve(project, registry))
    api = registry / "tickets/1.0.0/tickets.nxi"
    assert api.read_text().count("// @Available(Api)") == 2
    app = root / "shop"
    write(app / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\nfacade="1"\nsecond="1"')
    write(app / "src/other.nx", "class Other { read(n: int): int { return n; } }")
    run(sdk, app, "install", "--registry", registry)
    # A private receiver still distinguishes the selected overload. The
    # public receiver is now Api-only even when only read(int) is used.
    write(app / "src/ticket.nx", (lib / "src/ticket.nx").read_text())
    write(app / "src/reader.nx", (lib / "src/reader.nx").read_text().replace("@Available(ApplicationKind.Api)", ""))
    return app


def source(reverse, api):
    calls = ['    console.log(this.r.read(42));', '    console.log(this.r.read("a"));']
    if reverse:
        calls.reverse()
    return ("import { Reader as Alias } from 'facade';\nimport { Other } from './other.nx';\n" +
            "import { Reader as Second } from 'second';\n" +
            ("import { ApiApplication } from '@naxus/app';\n@ApiApplication() " if api else "") +
            "class App {\n  constructor(private r: Alias, private other: Other, private b: Second) {}\n  run() {\n" +
            "\n".join(calls) + "\n    console.log(this.other.read(3));\n"
            "    console.log(this.b.read(8));\n    console.log(this.r.read(7));\n    return 0.0;\n  }\n}\n")


def exercise(sdk, app, reverse):
    path = app / "src/main.nx"
    public = source(reverse, False)
    for text in (public, public.replace('read("a")', 'read(1)')):
        path.write_text(text)
        assert "Cli -> facade/Reader" in run(sdk, app, "check", status=1)
    restricted = public.replace("'facade'", "'./reader.nx'")
    path.write_text(restricted)
    output = run(sdk, app, "check", status=1).splitlines()
    start = position(restricted[:restricted.index('read("')])
    assert output[1:3] == [str(start["line"] + 1), str(start["character"] + 1)], output
    assert "Cli -> ./reader.nx/Reader.read" in output[3], output
    assert output[4:] == ["span", "4"], output
    text = source(reverse, True)
    path.write_text(text)
    assert run(sdk, app, "run").splitlines() == (["73", "42"] if reverse else ["42", "73"]) + ["3", "9", "7"]
    env = dict(os.environ, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"), NAXUS_DAEMON="reuse")
    with session(sdk / "bin/naxus-lsp", app, env=env) as wire:
        errors = wire.update(path, opening=True)
        assert not errors, errors
        for marker, target, signature in [
            ("r.r|ead(42", "tickets.nxi", "read(n: int)"),
            ('r.r|ead("', "tickets.nxi", "read(s: string)"),
            ("other.r|ead(3", "other.nx", "read(n: int)"),
            ("b.r|ead(8", "second.nxi", "read(n: int)"),
            ("r.r|ead(7", "tickets.nxi", "read(n: int)"),
        ]:
            result = wire.query("definition", path, text, marker)
            definition = next(app.rglob(target))
            body = definition.read_text()
            prefix = body[:body.index(signature)]
            expected = dict(uri=definition.as_uri(), range=dict(start=position(prefix), end=position(prefix + "read")))
            assert result == [expected], (marker, result, expected)
            hover = wire.query("hover", path, text, marker)
            assert len(hover["contents"]) == 1 and signature in str(hover), (marker, hover)
            offset = text.index(marker.replace("|", "")) + marker.index("|")
            response = subprocess.check_output([sdk / "bin/naxus-editor", "editor", path, "inspect", str(offset)],
                                               cwd=app, text=True).splitlines()
            assert response.count("symbol") == 1 and signature in response[3], response
            assert response[4:6] == [str(definition), str(len(prefix))], response
        errors = wire.update(path, 2, restricted)
        end = dict(line=start["line"], character=start["character"] + len("read"))
        assert len(errors) == 1 and errors[0]["range"] == dict(start=start, end=end), errors
        partial = text.replace('read("a")', "read()")
        assert wire.update(path, 3, partial)
        candidates = wire.query("definition", path, partial, "r.r|ead()")
        assert len(candidates) == 2, candidates
        assert len({c["range"]["start"]["line"] for c in candidates}) == 2, candidates
        assert not wire.update(path, 4, text)
        assert len(wire.query("definition", path, text, 'r.r|ead("')) == 1


def workspace(sdk, root):
    lib = root / "tickets"
    app = root / "shop"
    write(root / "naxus.workspace.toml", '[packages]\ntickets="tickets"\nshop="shop"')
    write(lib / "naxus.toml", 'name="tickets"\nversion="1.0.0"')
    write(lib / "src/main.nx", """import { Module } from '@naxus/app';
import { Reader as Source } from './reader.nx';
@Module({ exports: [Source] }) class Tickets {}""")
    write(app / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\ntickets="workspace:tickets"')
    main = app / "src/main.nx"
    write(main, """import { Reader as Alias } from 'tickets';
class App { constructor(private r: Alias) {}
  run() { console.log(this.r.read("𠮷")); console.log(this.r.read(42)); return 0.0; }
}""")
    source = lib / "src/reader.nx"
    interface = root / ".naxus/out/tickets/debug/tickets.nxi"
    methods = ["  read(n: int): int { return n; }", "  read(s: string): int { return 73; }"]
    for _ in range(2):
        write(source, "class Reader {\n" + "\n".join(methods) + "\n}")
        # A stale disposable interface must yield to source positions.
        for target in (source, interface):
            if target == interface:
                run(sdk, lib, "build")
            with session(sdk / "bin/naxus-lsp", app) as wire:
                assert not wire.update(main, opening=True)
                for marker, signature in [('r.r|ead("', "read(s: string)"), ("r.r|ead(42", "read(n: int)")]:
                    result = wire.query("definition", main, main.read_text(), marker)
                    text = target.read_text()
                    prefix = text[:text.index(signature)]
                    assert result == [dict(uri=target.as_uri(), range=dict(
                        start=position(prefix), end=position(prefix + "read")))], (marker, target, result)
        methods.reverse()
    print("workspace source, stale and regenerated public declarations passed")


def cached(sdk, app):
    write(app / "naxus.toml", 'name="cached"\nversion="1"')
    main = app / "src/main.nx"
    write(main, """import { Facade } from './facade.nx';
class App { constructor(private f: Facade) {} run() { console.log(this.f.value()); return 0.0; } }""")
    write(app / "src/facade.nx", """import { Reader } from './reader.nx';
class Facade { constructor(private r: Reader) {}
  value(): int { return this.r.read(42) + this.r.read(true); }
}""")
    reader = app / "src/reader.nx"
    write(reader, """class Reader {
  read(flag: boolean): int { return 1; }
  read(n: int): int { return n; }
}""")

    def build(hits):
        result = run(sdk, app, "build", "--explain-cache")
        assert f"semantic receivers reused {hits} stored 2" in result, result
        assert subprocess.check_output([app / "out/debug/cached"], text=True) == "43\n"

    build(0)
    main.write_text(main.read_text() + "\n")
    build(2)
    cache = app / ".naxus/cache/self/semantic"
    before = cache.read_bytes()
    # Two single-byte operands precede the AST indices for this fixture.
    offset = before.index(b"invoke:Reader.read$.boolean,") + len(b"invoke:Reader.read$.boolean,") + 2
    for delta in (0, 2, 4, 6):
        data = cache.read_bytes()
        damaged = data[:offset + delta] + b"B" + data[offset + delta + 1:]
        assert damaged != data
        cache.write_bytes(damaged)
        cache.with_name(".semantic.naxus-sha256").write_text(sha256(damaged).hexdigest())
        main.write_text(main.read_text() + "\n")
        build(1)
        assert cache.read_bytes().splitlines()[1:] == before.splitlines()[1:]
    lines = reader.read_text().splitlines()
    lines[1], lines[2] = lines[2], lines[1]
    write(reader, "\n".join(lines))
    build(0)
    main.write_text(main.read_text() + "\n")
    build(2)
    print("cached caller, invalid site, declaration, positions and reordered methods passed")


if __name__ == "__main__":
    signal.alarm(120)
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as folder:
        # Use the same physical root as the compiler and LSP even when macOS
        # exposes the temporary directory through /var or /tmp.
        root = Path(folder).resolve(strict=True)
        workspace(sdk, root / "ws")
        cached(sdk, root / "cache")
        for decl in (False, True):
            app = package(sdk, root / str(decl), decl)
            for calls in (False, True):
                exercise(sdk, app, calls)
                print("passed declaration reversal", decl, "call reversal", calls)
