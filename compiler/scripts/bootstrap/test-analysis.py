"""Request boundaries on the same SDK, including stdio LSP and daemon reuse."""
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

Session = runpy.run_path(str(Path(__file__).with_name("test-daemon.py")))["Session"]

MODULE = """import { Module } from '@naxus/app';
import { Reader } from './reader.nx';
@Module({ exports: [Reader] })
class Tickets {}
"""
READER = """class Reader {
  make(): int { return 42; }
}
"""
BAD = READER.replace("42", '"text"')
APP = """import { Reader } from './reader.nx';
class App { constructor(private reader: Reader) {} run() { console.log(this.reader.make()); return 0.0; } }
"""
SUITE = """import { Test, Expect } from '@naxus/test';
class ReaderTest { @Test() works() { Expect.equal(1, 1); } }
"""
MANIFEST = 'name="tickets"\nversion="1"\n'


def invoke(root, command, *args):
    p = subprocess.run([command, *map(str, args)], cwd=root, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, timeout=30)
    return p.returncode, p.stdout


def diagnostic(result):
    status, data = result
    rows = data.decode().splitlines()
    sources = []
    while rows and rows[0] == "source":
        sources.append(rows[1])
        del rows[:2]
    assert len(sources) == len(set(sources)), sources
    assert status == int(bool(rows)), (status, data)
    return rows


def compare(sdk, root, main, reader, suite):
    cli, editor = sdk / "bin/naxus", sdk / "bin/naxus-editor"
    error = [str(reader), "2", "24", "expected int result"]
    overlay = root / "buffer"
    alias = MODULE.replace("Module }", "Module as Feature }").replace("@Module", "@Feature")
    custom = MODULE.replace("@naxus/app", "./module.nx")
    (root / "src/module.nx").write_text("@decorator() class Module {}")
    checks = [
        (main, MODULE, []), (reader, BAD, error), (reader, READER, []),
        (main, APP, []), (main, MODULE, []), (main, alias, []),
        (reader, BAD, error), (reader, READER, []),
        (main, custom, "expected standard Module import"),
        (main, MODULE, []), (main, "class App {", "parse"), (main, APP, []),
        (main, "class App { run() { return unknown; } }", "unknown"),
        (main, MODULE, []), (suite, SUITE, []),
        (suite, SUITE.replace("1, 1", "1"), "parse"), (suite, SUITE, []),
    ]
    session = Session(sdk, "--reuse", "--cli", cwd=root)
    try:
        for changed, contents, expected in checks:
            files = (suite,) if changed == suite else (main, reader)
            before = changed.read_text()
            overlay.write_text(contents)
            observed = []
            for unsaved in (True, False):
                if not unsaved:
                    changed.write_text(contents)
                for file in files:
                    args = ["editor", file, "diagnostics", 0]
                    if unsaved:
                        args.extend([changed, overlay])
                    for actual in [invoke(root, editor, *args), session.run(*args)]:
                        observed.append(diagnostic(actual))
                if unsaved:
                    assert changed.read_text() == before
            args = ["check", suite] if changed == suite else ["check"]
            saved = diagnostic(invoke(root, cli, *args))
            assert saved == diagnostic(session.run(*args)), saved
            assert all(rows == saved for rows in observed), (changed, contents, saved, observed)
            if isinstance(expected, str):
                assert expected in "\n".join(saved), (expected, saved)
            else:
                assert saved == expected, (expected, saved)
    finally:
        session.close()
    for args in [("graph", main), ("layout", main), ("compile", main), ("run",)]:
        status, data = invoke(root, cli, *args)
        assert status == 1 and b"module has no application entry" in data, (args, status, data)
    assert not (root / "out").exists() and not (root / ".naxus").exists()
    print("CLI, editor and reuse: saved and unsaved app, module, alias, custom decorator, suite, recovery")


def document_paths(sdk, root):
    # Reuse a resolved document within a request, never across requests.
    link = root / "current.nx"
    overlay = root / "buffer"
    daemon = Session(sdk, "--reuse", cwd=root)
    try:
        for name, source, edited in [("first", READER, BAD), ("second", BAD, READER)]:
            project = root / name
            project.mkdir()
            (project / "naxus.toml").write_text(MANIFEST)
            (project / "main.nx").write_text(APP)
            reader = project / "reader.nx"
            reader.write_text(source)
            link.symlink_to(reader)
            overlay.write_text(edited)
            error = [str(reader), "2", "24", "expected int result"]
            saved = diagnostic(invoke(project, sdk / "bin/naxus", "check"))
            assert saved == (error if source == BAD else []), saved
            for path in (link.name, reader, None):
                args = ["editor", link.name, "diagnostics", 0]
                if path:
                    args.extend([path, overlay])
                result = invoke(root, sdk / "bin/naxus-editor", *args)
                assert daemon.run(*args) == result, (name, path, result)
                expected = edited if path else source
                assert diagnostic(result) == (error if expected == BAD else []), result
            assert reader.read_text() == source
            link.unlink()
    finally:
        daemon.close()
    print("relative document, aliased overlay and retargeted project")


def partial(sdk, root, main):
    # Inspection can answer from just the declaration. An unrelated
    # dependency must still be read and rejected on the very next request.
    extra = root / "src/unused.nx"
    extra.write_text("class Unused {")
    text = "import { Unused } from './unused.nx';\n" + APP
    main.write_text(text)
    session = Session(sdk, "--reuse", "--cli", cwd=root)
    try:
        inspect = ("editor", main, "inspect", text.index(".make") + 2)
        result = session.run(*inspect)
        assert result[0] == 0 and b"Reader.make" in result[1], result
        assert (int(session.hits), int(session.misses)) == (0, 2)
        assert session.run(*inspect) == result
        assert (int(session.hits), int(session.misses)) == (2, 0)
        for args in [("editor", main, "diagnostics", 0), ("check",), ("build",)]:
            code, data = session.run(*args)
            assert code == 1 and b"parse" in data, (args, code, data)
        assert not (root / "out").exists()
        # With no matching member the narrowed lookup must expand.
        ghost = root / "missing"
        ghost.write_text(text.replace(".make", ".gone"))
        code, data = session.run(*inspect, main, ghost)
        assert code == 1 and b"parse" in data, (code, data)
        extra.write_text("class Unused {}")
        assert session.run("editor", main, "diagnostics", 0)[0] == 0
        assert session.run("check")[0] == 0
        assert int(session.hits) == 3
        # Reusing parsed text says nothing about the validity of a body.
        reader = root / "src/reader.nx"
        reader.write_text(BAD)
        assert session.run(*inspect) == result
        assert diagnostic(session.run("check")) == [str(reader), "2", "24", "expected int result"]
        reader.write_text(READER)
        assert session.run("check")[0] == 0
        extra.write_text("class Unused {")
        assert session.run(*inspect) == result
        assert session.run("check")[0] == 1
    finally:
        session.close()
    main.write_text(MODULE)
    print("partial inspect 2 files, full check 3 files, query expansion and reuse isolation")


def environment(sdk, root, main, suite):
    cli, editor = sdk / "bin/naxus", sdk / "bin/naxus-editor"
    manifest = root / "naxus.toml"
    main.write_text('class App { run(){ let xs=new List<int> {}; return 0.0; } }')
    for target in ["native", "js", "native"]:
        manifest.write_text(MANIFEST + f'target="{target}"\n')
        result = diagnostic(invoke(root, cli, "check"))
        assert result == diagnostic(invoke(root, editor, "editor", main, "diagnostics", 0))
        if target == "js":
            assert "NX2603 unsupported JS operation: list" in result[3] and result[4:] == ["span", "3"], result
        else:
            assert result == [], result
    manifest.write_text(MANIFEST + '[dev-dependencies]\nabsent="1"\n')
    assert invoke(root, cli, "check")[0] == 0
    assert invoke(root, editor, "editor", main, "diagnostics", 0)[0] == 0
    for result in (invoke(root, cli, "check", suite), invoke(root, editor, "editor", suite, "diagnostics", 0)):
        assert result[0] == 1 and b"NX2611" in result[1], result
    manifest.write_text(MANIFEST)
    main.write_text(MODULE)
    print("native / JS validation, test-only dependency and preflight isolation")


def module_targets(sdk, root):
    # A document inside nested target directories selects the closest
    # implementation. Switching between siblings cannot retain bindings.
    for index, (native, browser) in enumerate([("src", "src/browser"), ("src/native", "src"),
                                                 ("src/native", "src/browser")]):
        project = root / str(index)
        project.mkdir()
        (project / "naxus.toml").write_text(MANIFEST + 'type="module"\n' +
                                            f'[target.native]\nsrc="{native}"\n[target.js]\nsrc="{browser}"\n')
        for src, text in [(native, READER), (browser, BAD)]:
            directory = project / src
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "main.nx").write_text(MODULE)
            (directory / "reader.nx").write_text(text)
        session = Session(sdk, "--reuse", "--cli", cwd=project)
        try:
            for src in (browser, native, browser):
                main, reader = (project / src / f for f in ("main.nx", "reader.nx"))
                expected = [] if src == native else [str(reader), "2", "24", "expected int result"]
                assert diagnostic(invoke(project, sdk / "bin/naxus", "check", main)) == expected
                for file in (main, reader):
                    args = ("editor", file, "diagnostics", 0)
                    assert diagnostic(invoke(project, sdk / "bin/naxus-editor", *args)) == expected
                    assert diagnostic(session.run(*args)) == expected
        finally:
            session.close()
    print("nested and sibling module targets, switched main and imported document")


def lsp(server, root, main, reader, suite):
    seq = 0

    def read():
        headers = {}
        while (line := server.stdout.readline()) != b"\r\n":
            assert line, "LSP closed before completing the request"
            key, value = line.split(b":", 1)
            headers[key.lower()] = value.strip()
        return json.loads(server.stdout.read(int(headers[b"content-length"])))

    def send(method, params, request=False):
        nonlocal seq
        frame = dict(jsonrpc="2.0", method=method)
        if params is not None:
            frame["params"] = params
        if request:
            seq += 1
            frame["id"] = seq
        body = json.dumps(frame).encode()
        server.stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        server.stdin.flush()
        if request:
            while True:
                reply = read()
                if reply.get("id") == seq:
                    assert "error" not in reply, reply
                    return reply["result"]

    def edit(path, version, text, reason=None):
        doc = dict(uri=path.as_uri(), version=version)
        if version == 1:
            send("textDocument/didOpen", dict(textDocument=dict(**doc, text=text, languageId="naxus")))
        else:
            send("textDocument/didChange", dict(textDocument=doc, contentChanges=[dict(text=text)]))
        while True:
            frame = read()
            if frame.get("method") != "textDocument/publishDiagnostics":
                continue
            data = frame["params"]
            if data["uri"] != path.as_uri():
                assert not data["diagnostics"], data
                continue
            assert data.get("version") == version, data
            errors = data["diagnostics"]
            if reason:
                assert len(errors) == 1 and reason in errors[0]["message"], data
                if path == reader:
                    assert errors[0]["range"]["start"] == dict(line=1, character=23), data
            else:
                assert not errors, data
            return

    caps = dict(textDocument=dict(publishDiagnostics=dict(versionSupport=True)))
    send("initialize", dict(rootUri=root.as_uri(), capabilities=caps), True)
    send("initialized", {})
    # First open only the dependency. Compare each unsaved change with
    # a new revision of the same text after writing the workspace copy.
    edit(reader, 1, READER)
    edit(reader, 2, BAD, "expected int result")
    assert reader.read_text() == READER
    reader.write_text(BAD)
    edit(reader, 3, BAD, "expected int result")
    edit(reader, 4, READER)
    assert reader.read_text() == BAD
    reader.write_text(READER)
    edit(reader, 5, READER)
    edit(main, 1, MODULE)
    edit(reader, 6, BAD, "expected int result")
    edit(reader, 7, READER)
    edit(main, 2, APP)
    main.write_text(APP)
    edit(main, 3, APP)
    edit(main, 4, "class App { run() { return unknown; } }", "unknown")
    edit(main, 5, MODULE)
    main.write_text(MODULE)
    edit(main, 6, MODULE)
    edit(suite, 1, SUITE)
    malformed = SUITE.replace("1, 1", "1")
    edit(suite, 2, malformed, "parse")
    suite.write_text(malformed)
    edit(suite, 3, malformed, "parse")
    edit(suite, 4, SUITE)
    suite.write_text(SUITE)
    edit(suite, 5, SUITE)
    send("shutdown", None, True)
    send("exit", None)
    assert main.read_text() == MODULE and reader.read_text() == READER and suite.read_text() == SUITE


def verify(sdk, root):
    main = root / "src/main.nx"
    reader = root / "src/reader.nx"
    suite = root / "src/reader.test.nx"
    main.parent.mkdir()
    (root / "naxus.toml").write_text(MANIFEST)
    main.write_text(MODULE)
    reader.write_text(READER)
    suite.write_text(SUITE)
    compare(sdk, root, main, reader, suite)
    document_paths(sdk, root)
    partial(sdk, root, main)
    environment(sdk, root, main, suite)
    module_targets(sdk, root)
    for mode in ("", "fresh", "reuse"):
        env = dict(os.environ, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"))
        env.pop("NAXUS_DAEMON", None)
        if mode:
            env["NAXUS_DAEMON"] = mode
        with subprocess.Popen([sdk / "bin/naxus-lsp"], env=env, cwd=root, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as server:
            try:
                lsp(server, root, main, reader, suite)
                server.stdin.close()
                assert server.wait(timeout=5) == 0
            finally:
                if server.poll() is None:
                    server.kill()
        print("stdio LSP", mode or "single", "reader alone, both files, switch, suites and versioned clears")


if __name__ == "__main__":
    signal.alarm(120)
    os.environ.pop("NAXUS_SDK", None)
    with TemporaryDirectory() as temp:
        verify(Path(sys.argv[1]).resolve(strict=True), Path(temp).resolve())
