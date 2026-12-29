"""Compare one-shot inspection, daemon reuse and a single live LSP editing session."""
import os
from pathlib import Path
import runpy
import shutil
import signal
import sys
from tempfile import TemporaryDirectory

support = runpy.run_path(str(Path(__file__).with_name("test-public-conditions.py")))
fixture, run = support["fixture"], support["run"]
session, position, Session = support["session"], support["position"], support["Session"]
APP = support["APP"].replace("console.log", 'let label = "𠮷"; console.log')
SITES = (("R|eader", "Reader"), ("r: R|eader", "Reader"), ("r.m|ake", "make"))


def inspect(main, text, marker, overlays=()):
    left, right = marker.split("|")
    return "editor", main, "inspect", text.index(left + right) + len(left), *overlays


def symbol(name, path, text):
    kind = "type" if name == "Reader" else "method"
    detail = name if kind == "type" else "Reader.make(): int"
    offset = text.index(name, text.index("class Reader"))
    return ["symbol", kind, name, detail, str(path), str(offset), "0"]


def edits(sdk, server, root, direct, mode):
    lib, app, api = fixture(root, direct)
    main, reader, ticket = app / "src/main.nx", lib / "src/reader.nx", lib / "src/ticket.nx"
    main.write_text(APP)
    saved = reader.read_text()
    # The old reproduction omitted the type guarantee. Keep the author's
    # negative case separate from navigation in a valid workspace.
    reader.write_text(saved.replace("@Available(ApplicationKind.Cli)\n", ""))
    missing = "missing @Available for public type /Reader"
    for cmd in ("check", "build"):
        run(sdk, lib, cmd, error=missing)
    run(sdk, lib, "editor", reader, "diagnostics", 0, tool="naxus-editor", error=missing)
    reader.write_text(saved)
    run(sdk, lib, "check")
    run(sdk, app, "check")
    assert not api.exists()

    def added(text):
        return "// 𠮷\n" + text.replace("  make()", '  label(): string { return "𠮷"; } make()')

    env = dict(os.environ, NAXUS_DAEMON=mode)
    with session(server, app, env=env) as wire:
        assert not wire.update(main, opening=True), wire.notifications

        def expect(stage, target, edit=None):
            overlays = ()
            text = target.read_text()
            if edit:
                path, value = edit
                overlay = root / "overlay"
                overlay.write_text(value)
                overlays = path, overlay
                if path == target:
                    text = value
            for marker, name in SITES:
                expected = symbol(name, target, text)
                rows = run(sdk, app, *inspect(main, APP, marker, overlays), tool="naxus-editor").splitlines()
                assert rows == expected, (stage, marker, rows, expected)
                prefix = text[:int(expected[5])]
                span = dict(start=position(prefix), end=position(prefix + name))
                result = wire.query("definition", main, APP, marker)
                assert result == [dict(uri=target.as_uri(), range=span)], (stage, marker, result, span)
                if stage in ("added", "saved", "unresolved-body") and name == "make":
                    assert span["start"]["character"] == len(prefix.split("\n")[-1]) + 1
            print(mode, "direct" if direct else "indirect", stage, target.name, span)

        expect("unbuilt", reader)
        assert not api.exists()
        run(sdk, lib, "build")
        original = api.read_bytes()
        assert original.count(b"// @Available(Cli)") == 2
        expect("built", api)
        assert run(sdk, app, "run") == "42"
        assert not wire.update(reader, opening=True)
        assert not wire.update(reader, 2, added(saved))
        expect("added", reader, (reader, added(saved)))
        assert reader.read_text() == saved and api.read_bytes() == original
        assert not wire.update(reader, None)
        expect("discarded", api)
        value = saved.replace("42", "43")
        assert not wire.update(reader, 3, value, opening=True)
        expect("unsaved-value", api, (reader, value))
        reader.write_text(value)
        wire.send("textDocument/didSave", dict(textDocument=dict(uri=reader.as_uri())))
        assert not wire.update(reader, None)
        expect("value", api)
        run(sdk, app, "check")
        assert run(sdk, app, "run") == "43"
        assert api.read_bytes() == original
        # The selected source is unchanged. Only its transitive dependency
        # changes the inferred member bounds. Discard it without saving.
        wider = ticket.read_text().replace("Kind.Cli", "Kind.Api, ApplicationKind.Cli")
        assert not wire.update(ticket, 1, wider, opening=True)
        expect("dependency", reader, (ticket, wider))
        assert not wire.update(ticket, None)
        expect("restored", api)
        changed = added(value)
        assert not wire.update(reader, 4, changed, opening=True)
        reader.write_text(changed)
        wire.send("textDocument/didSave", dict(textDocument=dict(uri=reader.as_uri())))
        assert not wire.update(reader, None)
        expect("saved", reader)
        run(sdk, lib, "check")
        run(sdk, app, "check")
        assert api.read_bytes() == original
        run(sdk, lib, "build")
        rebuilt = api.read_bytes()
        assert rebuilt != original and b"label(): string;" in rebuilt
        expect("rebuilt", api)
        assert run(sdk, app, "run") == "43"
        broken = added(value).replace("return t.value;", "return missing;")
        assert wire.update(reader, 5, broken, opening=True)
        expect("unresolved-body", reader, (reader, broken))
        assert not wire.update(reader, None)
        expect("recovered", api)
        assert api.read_bytes() == rebuilt
        return original, rebuilt


def scope(sdk, root):
    lib, app, api = fixture(root)
    run(sdk, lib, "build")
    main = app / "src/main.nx"
    extra = main.with_name("unused.nx")
    extra.write_text("class Unused {")
    text = "import { Unused } from './unused.nx';\n" + APP
    main.write_text(text)
    worker = Session(sdk, "--reuse", "--cli", cwd=app)
    try:
        total = 0
        for marker, name in SITES * 2:
            code, data = worker.run(*inspect(main, text, marker))
            assert code == 0 and data.decode().splitlines() == symbol(name, api, api.read_text()), data
            counts = int(worker.hits), int(worker.misses)
            if not total:
                total = counts[1]
                assert counts[0] == 0 and total >= 4
            else:
                assert counts == (total, 0), counts
        assert worker.run("check")[0] == 1
        extra.write_text("class Unused {}")
        assert worker.run("check") == (0, b"")
        # The parser exception discards the entire daemon generation.
        assert (int(worker.hits), int(worker.misses)) == (0, total + 1)
        assert worker.run("check") == (0, b"")
        assert (int(worker.hits), int(worker.misses)) == (total + 1, 0)
        print("narrowed files", total, "full check", total + 1)
    finally:
        worker.close()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    signal.alarm(120)
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as work:
        root = Path(work).resolve()
        # Make any single-shot fallback observable in a disposable SDK.
        server = shutil.copytree(sdk, root / "server") / "bin/naxus-lsp"
        editor = server.with_name("naxus-editor")
        assert editor.is_file() and not editor.is_symlink()
        editor.write_text('#!/bin/sh\necho retry >> "${0%/*}/attempts"\nexit 97\n')
        editor.chmod(0o700)
        for mode in ("fresh", "reuse"):
            direct, indirect = (edits(sdk, server, root / mode / str(case), case, mode) for case in (True, False))
            assert direct == indirect
        assert not editor.with_name("attempts").exists()
        scope(sdk, root / "scope")
