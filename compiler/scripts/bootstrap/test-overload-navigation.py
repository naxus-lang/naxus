"""Check selected signatures and unfinished calls against physical declarations."""
import os
from pathlib import Path
from publication_fixture import approve
import runpy
import shutil
import signal
import sys
from tempfile import TemporaryDirectory

nav = runpy.run_path(str(Path(__file__).with_name("test-workspace-navigation.py")))
inspect, session, position = nav["inspect"], nav["session"], nav["position"]
run, write = nav["run"], nav["support"]["write"]
INT, STRING = "value: int", "name: string"
METHODS = {INT: "return value;", STRING: "return 73;"}
ROUTES = {"r": "/Reader", "s": "/catalog/Reader"}


def reader(order):
    # A supplementary character before each name distinguishes scalars
    # from both UTF-8 bytes and UTF-16 code units in the source file.
    return 'class Reader {\n  note(): string { return "𠮷"; } ' + "".join(
        f" read({param}): int {{ {METHODS[param]} }} " for param in order
    ) + '  forward(): int { return this.read("x"); }\n}\n'


def program(paths, reverse):
    imports = [f"import {{ Reader as {name} }} from '{path}';"
               for name, path in zip(("First", "Second"), paths)]
    args = ["private r: First", "private s: Second"][:len(paths)]
    calls = [f"console.log(this.{field}.read({arg}));"
             for field in list(ROUTES)[:len(paths)] for arg in ("42", '"x"')]
    if reverse:
        calls.reverse()
        imports.reverse()
    return ("\n".join(imports) + "\nclass App {\n  constructor(" + ", ".join(args)
            + ') {}\n  run() { let note = "𠮷"; ' + " ".join(calls) + " return 0.0; }\n}\n")


def expect(sdk, wire, main, text, target, field, argument, params, overlay=()):
    marker = f"{field}.r|ead({argument})"
    body = target.read_text()
    section = body.index("// " + ROUTES[field] + "\n") if target.suffix == ".nxi" else 0
    rows, locations, details = [], [], []
    for param in params:
        name = f"read({param}): int"
        start = body.index(name, section)
        detail = "Reader." + name
        rows.extend(["symbol", "method", "read", detail, str(target), str(start), "1", param])
        details.append(dict(language="naxus", value=detail))
        prefix = body[:start]
        span = dict(start=position(prefix), end=position(prefix + "read"))
        locations.append(dict(uri=target.as_uri(), range=span))
    got = run(sdk, main.parents[1], *inspect(main, text, marker, overlay), tool="naxus-editor")
    assert got.splitlines() == rows, (marker, got, rows)
    result = wire.query("definition", main, text, marker)
    assert result == locations, (marker, result, locations)
    hover = wire.query("hover", main, text, marker)
    assert hover and hover["contents"] == details, (marker, hover, details)


def exercise(sdk, server, mode, app, paths, order, target, build=None):
    main = app / "src/main.nx"
    fields = list(ROUTES)[:len(paths)]
    for reverse in (False, True):
        text = program(paths, reverse)
        write(main, text)
        env = dict(os.environ, NAXUS_DAEMON=mode)
        with session(server, app, env=env) as wire:
            assert not wire.update(main, opening=True), wire.notifications

            def resolved():
                for field in fields:
                    expect(sdk, wire, main, text, target, field, "42", [INT])
                    expect(sdk, wire, main, text, target, field, '"x"', [STRING])

            resolved()
            if build and not reverse:
                lib, api = build
                run(sdk, lib, "build")
                target = api
                resolved()
                # Change just the public file, without restarting or touching
                # any source. An invalid section cannot leak through a cache hit.
                good = api.read_text()
                saved = api.rename(api.with_suffix(".saved"))
                api.write_text(good.replace("read(name:", "read(other:", 1))
                target = lib / "src/reader.nx"
                resolved()
                saved.replace(api)
                target = api
                resolved()
            for index, field in enumerate(fields):
                partial = text.replace(f'{field}.read("x")', f"{field}.read()")
                overlay = app / "overlay"
                write(overlay, partial)
                assert wire.update(main, 2 + index * 2, partial)
                expect(sdk, wire, main, partial, target, field, "", order, (main, overlay))
                assert not wire.update(main, 3 + index * 2, text)
                expect(sdk, wire, main, text, target, field, '"x"', [STRING])
        assert run(sdk, app, "run").splitlines() == (["73", "42"] if reverse else ["42", "73"]) * len(fields)
        print(mode, app.name, target.name, order, "reversed calls", reverse)


def native(sdk, root, lib, api):
    registry = root / "registry"
    write(registry / ".naxus-registry", "navigation")
    facade = root / "facade"
    write(facade / "naxus.toml", 'name="facade"\nversion="1.0.0"\n[dependencies]\ntickets="1"\n')
    write(facade / "src/main.nx", """import { Module } from '@naxus/app';
import { Reader as Original } from 'tickets/catalog';
@Module({ exports: [Original] }) class Facade {}
""")
    for project in (lib, facade):
        (registry / project.name).mkdir()
        if project == facade:
            run(sdk, project, "install", "--registry", registry)
            run(sdk, project, "build")
        run(sdk, project, *approve(project, registry))
    app = root / "consumer"
    write(app / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\ntickets="1"\nfacade="1"\n')
    run(sdk, app, "install", "--registry", registry)
    package = app / ".naxus/packages/tickets/1.0.0"
    target = package / "tickets.nxi"
    assert not (package / "src").exists() and (package / "tickets.nxi.o").is_file()
    assert target.read_bytes() == api.read_bytes()
    return app, target


def restored(sdk, app, lib, api, order):
    # The same syntax can be reused while the physical definition changes.
    main = app / "src/main.nx"
    source = lib / "src/reader.nx"
    text = main.read_text()
    args = inspect(main, text, 's.r|ead("x")')
    worker = nav["Session"](sdk, "--reuse", "--cli", cwd=app)
    try:
        def check(target, misses):
            status, data = worker.run(*args)
            rows = data.decode().splitlines()
            body = target.read_text()
            start = body.index("// /catalog/Reader") if target == api else 0
            offset = body.index("read(name: string)", start)
            assert status == 0 and rows.count("symbol") == 1, rows
            assert rows[3:6] == ["Reader.read(name: string): int", str(target), str(offset)], rows
            assert int(worker.hits) > 0
            if misses is not None:
                assert int(worker.misses) == misses, (worker.hits, worker.misses)
        check(api, None)
        check(api, 0)
        original = source.read_text()
        write(source, reader(order[::-1]))
        check(source, 1)
        check(source, 0)
        write(source, original)
        check(api, 0)
    finally:
        worker.close()


def inferred(sdk, server, mode, app, order):
    main = app / "src/main.nx"
    code = """import { Reader } from './reader.nx';
class App {
  constructor(private r: Reader) {}
  run() { let a = this.r.read(42); let b = this.r.read("x"); console.log(a); console.log(b); return 0.0; }
}
"""
    write(main, code)
    source = reader(order).replace("read(name: string): int { return 73;", "read(name: string): string { return name;")
    write(main.with_name("reader.nx"), source.replace("forward(): int", "forward(): string"))
    with session(server, app, env=dict(os.environ, NAXUS_DAEMON=mode)) as wire:
        assert not wire.update(main, opening=True)
        for name, ty in (("a", "int"), ("b", "string")):
            marker = f"let |{name} ="
            response = run(sdk, app, *inspect(main, code, marker), tool="naxus-editor")
            detail = f"{name}: {ty}"
            assert response.splitlines()[2:4] == [name, detail], response
            hover = wire.query("hover", main, code, marker)
            assert hover["contents"] == [dict(language="naxus", value=detail)], hover


WIDTHS = ("class Reader { read(value: int): int { return 32; } "
          "read(value: i64): int { if (value == 9007199254740993) { return 64; } return 0; } }\n")


def widths(sdk, server, app, mode, target, path):
    main = app / "src/main.nx"
    text = (f"import {{ Reader }} from '{path}';\n"
            "class App { constructor(private r: Reader) {}\n"
            "  run() { let a: i32 = 42; let b: i64 = 9007199254740993; "
            "console.log(this.r.read(a)); console.log(this.r.read(b)); return 0.0; } }\n")
    write(main, text)
    with session(server, app, env=dict(os.environ, NAXUS_DAEMON=mode)) as wire:
        assert not wire.update(main, opening=True), wire.notifications
        expect(sdk, wire, main, text, target, "r", "a", [INT])
        expect(sdk, wire, main, text, target, "r", "b", ["value: i64"])
        assert wire.update(main, 2, text.replace("42", "2147483648"))
        assert not wire.update(main, 3, text)
        expect(sdk, wire, main, text, target, "r", "b", ["value: i64"])
        # Only the operands change. The cached declaration at the call must
        # follow the inferred product type, including in a restored package.
        product = text.replace("return 0.0;", "let n: int = 50000; let product = n * n; "
                               "console.log(this.r.read(product)); return 0.0;")
        overlay = app / "overlay"
        for version, expression, param in ((4, "n * n", INT), (5, "i64(n) * i64(n)", "value: i64")):
            edited = product.replace("n * n", expression)
            write(overlay, edited)
            assert not wire.update(main, version, edited), wire.notifications
            expect(sdk, wire, main, edited, target, "r", "product", [param], (main, overlay))
    assert run(sdk, app, "run").splitlines() == ["32", "64"]


def matrix(sdk, server, root, mode):
    lib, app, api = nav["support"]["routes"](root / "ws", False)
    local = root / "local"
    write(local / "naxus.toml", 'name="local"\nversion="1"\n')
    write(local / "src/reader.nx", WIDTHS)
    widths(sdk, server, local, mode, local / "src/reader.nx", "./reader.nx")
    for i, order in enumerate(((INT, STRING), (STRING, INT))):
        source = lib / "src/reader.nx"
        write(source, reader(order))
        other = local / "src/reader.nx"
        write(other, reader(order))
        exercise(sdk, server, mode, local, ["./reader.nx"], order, other)
        inferred(sdk, server, mode, local, order)
        # The second iteration starts with a stale definition in the old order.
        assert api.exists() == bool(i)
        exercise(sdk, server, mode, app, ["tickets", "tickets/catalog"], order, source, (lib, api))
        if mode == "reuse":
            restored(sdk, app, lib, api, order)
        consumer, target = native(sdk, root / str(i), lib, api)
        exercise(sdk, server, mode, consumer, ["tickets", "facade"], order, target)

    write(lib / "src/reader.nx", WIDTHS)
    run(sdk, lib, "build")
    consumer, target = native(sdk, root / "widths", lib, api)
    widths(sdk, server, consumer, mode, target, "tickets")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    signal.alarm(120)
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        server = shutil.copytree(sdk, root / "server") / "bin/naxus-lsp"
        editor = server.with_name("naxus-editor")
        assert editor.is_file() and not editor.is_symlink()
        editor.write_text('#!/bin/sh\necho retry >> "${0%/*}/attempts"\nexit 97\n')
        editor.chmod(0o700)
        for mode in ("fresh", "reuse"):
            matrix(sdk, server, root / mode, mode)
        assert not editor.with_name("attempts").exists()
