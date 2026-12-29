"""Workspace isolation (#50) and CLI/SDK analysis parity (#56)."""
import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory

from lsp_client import position, session

GOOD = "class App { run() { return 0.0; } }\n"
BAD = "class App { run() { let value = ; return 0.0; } }\n"
API = """import { ApiApplication } from '@naxus/app';
import { HttpServer } from '@naxus/http';
@ApiApplication()
class App {
  constructor(private server: HttpServer) {}
  run() { console.log(1); return 0.0; }
}
"""
CLI = API.replace("@ApiApplication()\n", "")
IMPORT = CLI.replace("  constructor(private server: HttpServer) {}\n", "")


def setup(root):
    for name in "ABCE":
        folder = root / name
        folder.mkdir()
        (folder / "helper.nx").write_text("class Helper { here() { return 1.0; } }\n")
        (folder / "row.nx").write_text("struct Row { id: int; " + name.lower() + "Only: int; }")
        for color in ("Red", "Blue"):
            (folder / (color.lower()+".nx")).write_text(
                "struct "+color+" { id: int; "+color.lower()+"Field: int; }\n")
        color = "Red" if name == "A" else "Blue"
        (folder / "factory.nx").write_text(
            "import { "+color+" } from './"+color.lower()+".nx';\nclass Factory { make(): "+color+
            " { return new "+color+" { id: 1, "+color.lower()+"Field: 2 }; } }\n")
        if name in "AC":
            (folder / "main.nx").write_text(PROBE.replace("double(value.id)", "missing"+name))
        else:
            (folder / "app.nx").write_text(PROBE)
    other = root / "other"
    other.mkdir()
    (other / "main.nx").write_text(BAD)


PROBE = """import { Red } from './red.nx';
import { Blue } from './blue.nx';
import { Factory } from './factory.nx';
import { Helper } from './helper.nx';
import { Row } from './row.nx';
class App {
  constructor(private factory: Factory, private dep: Helper) {}
  run() {
    let value = this.factory.make();
    let local = this.dep.here();
    console.log(offsetOf<Row>("id"));
    return double(value.id);
  }
}
"""


def workspace(binary, root, order, target):
    app = root / target / "app.nx"
    other = root / "other/main.nx"
    trace = []
    with session(binary, root, [root / f for f in order]) as client:
        def record(path, version=1, text=None, opening=False):
            issues = client.update(path, version, text, opening=opening)
            trace.append((path.as_uri(), version, issues))
            return issues

        def navigation():
            for definition, completion, filename, name, required in (
                    ("dep.h|ere", "dep.|here", "helper.nx", "here", {"here"}),
                    ("value.i|d", "value.|id", "blue.nx", "id", {"id", "blueField"}),
                    ("offsetOf<R|ow>", 'offsetOf<Row>("|id"', "row.nx", "Row", {"id", target.lower()+"Only"})):
                locations = client.query("definition", app, PROBE, definition)
                items = client.query("completion", app, PROBE, completion) or []
                labels = [item["label"] for item in items]
                source = app.with_name(filename)
                prefix = source.read_text().split(name)[0]
                assert locations == [{"uri": source.as_uri(), "range": dict(
                    start=position(prefix), end=position(prefix + name))}], locations
                assert required <= set(labels), items
                assert not set(labels).intersection(("redField", "aOnly", "cOnly")), labels
                trace.append((locations, sorted(items, key=lambda item: item["label"])))

        assert not record(app, opening=True), trace
        navigation()
        independent = record(other, opening=True)
        assert len(independent) == 1 and "parse" in independent[0]["message"], trace
        # A watched dependency changes on disk without a notification.
        # Only the save scan can discover this change, so waiting for it
        # cannot accidentally pass by cancelling the save with another edit.
        barrier = root / "barrier/main.nx"
        barrier.parent.mkdir(exist_ok=True)
        barrier.write_text("import { Dep } from './dep.nx'; class App { constructor(private d: Dep) {} run() { return this.d.ok(); } }")
        dependency = barrier.with_name("dep.nx")
        valid = "class Dep { ok() { return 0.0; } }"
        broken = "class Dep { ok() { return ; }"
        dependency.write_text(valid)
        assert not record(barrier, opening=True), trace

        def save(text, dep, expected):
            app.write_text(text)
            dependency.write_text(dep)
            client.diagnostics.pop(dependency.as_uri(), None)
            client.send("textDocument/didSave", dict(textDocument=dict(uri=app.as_uri())))
            saved = client.wait(dependency, None)
            if dep == broken:
                assert len(saved) == 1 and "parse" in saved[0]["message"], saved
            else:
                assert not saved, saved
            trace.append((dependency.as_uri(), None, saved))
            assert client.diagnostics[app.as_uri()] == expected, trace

        error = record(app, 2, BAD)
        assert error == independent and app.read_text() == PROBE, trace
        save(BAD, broken, error)
        assert not record(app, None)
        assert record(app, opening=True) == error
        assert not record(app, 2, PROBE)
        navigation()

        # Without a project entry, the document determines the application kind.
        # HttpServer is public, but only Api may inject it.
        assert not record(app, 3, API)
        denied = record(app, 4, CLI)
        issue, = denied
        prefix = CLI[:CLI.rindex("HttpServer")]
        assert issue["message"] == "@Available: unavailable dependency Cli -> @naxus/http/HttpServer", issue
        assert issue["severity"] == 1 and issue["range"] == dict(
            start=position(prefix), end=position(prefix + "H")), issue
        assert app.read_text() == BAD
        save(CLI, valid, denied)
        assert not record(app, None)
        assert record(app, opening=True) == denied
        assert not record(app, 2, IMPORT)
        assert not record(app, 3, API)
        assert app.read_text() == CLI
        save(API, broken, [])
        assert not record(app, None)
        assert not record(app, opening=True)
        assert client.diagnostics[other.as_uri()] == independent
    app.write_text(PROBE)
    assert [p["uri"] for p in client.notifications].count(other.as_uri()) == 1
    assert all(p["uri"] in {app.as_uri(), other.as_uri(), barrier.as_uri(), dependency.as_uri()}
               for p in client.notifications), client.notifications
    reports = [(p.get("version"), p["diagnostics"]) for p in client.notifications if p["uri"] == app.as_uri()]
    assert reports == [
        (1, []), (2, error), (None, []),
        (1, error), (2, []), (3, []), (4, denied), (None, []),
        (1, denied), (2, []), (3, []), (None, []),
        (1, []),
    ], reports
    return trace


def isolation(sdk, root):
    setup(root)
    binary = sdk / "bin/naxus-lsp"
    for target in "BE":
        alone = workspace(binary, root, "", target)
        for order in ("AB", "BA", "ABC", "CBA"):
            actual = workspace(binary, root, order, target)
            assert actual == alone, (target, order, actual, alone)
    print("#50 B/E standalone and AB BA ABC CBA: definitions, ranges, completions, "
          "public type availability, diagnostics and reopen OK")


UNAVAILABLE = "@Available: unavailable dependency Cli -> @naxus/http/HttpServer"


def check(sdk, file, denied_at=None):
    result = subprocess.run([sdk / "bin/naxus", "check", file], cwd=file.parent,
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == int(denied_at is not None), result
    if denied_at is not None:
        path, row, column, message = result.stdout.splitlines()
        assert Path(path) == file and (int(row), int(column)) == denied_at, result
        assert message == UNAVAILABLE, result


def availability(sdk, root):
    assert "@Available(ApplicationKind.Api)" in (sdk / "packages/@naxus/http/http-server.nx").read_text()
    binary = sdk / "bin/naxus-lsp"
    project = root / "project"
    (project / "src").mkdir(parents=True)
    (project / "naxus.toml").write_text('name = "demo"\nversion = "0.1.0"\n')
    app = project / "src/main.nx"
    # With a supplementary character before the injection, subtracting one
    # from the CLI column would give the wrong UTF-16 offset.
    def wide(source):
        return source.replace("class App {\n", 'class App { note(): string { return "文𠮷"; } ')

    denied = {CLI: (4, 31), wide(CLI): (3, 75)}
    for source in (IMPORT, CLI, API, wide(IMPORT), wide(CLI), wide(API)):
        app.write_text(source)
        check(sdk, app, denied.get(source))
        with session(binary, root) as client:
            def verify(text, version):
                issues = client.update(app, version, text, opening=version == 1)
                if text in denied:
                    prefix = text[:text.rindex("HttpServer")]
                    span = dict(start=position(prefix), end=position(prefix + "H"))
                    assert len(issues) == 1 and issues[0]["message"] == UNAVAILABLE, issues
                    assert issues[0]["severity"] == 1 and issues[0]["range"] == span, issues
                else:
                    assert not issues, issues
                assert app.read_text() == source
            verify(source, 1)
            if source in (API, wide(API)):
                edits = (CLI, API, IMPORT, CLI, API)
                if source == wide(API):
                    edits = tuple(map(wide, edits))
                for version, text in enumerate(edits, 2):
                    verify(text, version)
        assert all(p["uri"] == app.as_uri() for p in client.notifications), client.notifications

    subprocess.run([sdk / "bin/naxus", "new", "api", "--template", "http"], cwd=root, check=True)
    for name in ("api", "web", "web-pg"):
        if name != "api":
            shutil.copytree(Path(__file__).resolve().parents[3]/"compiler/examples"/name, root/name)
        file = root/name/("src/main.nx" if name == "api" else "main.nx")
        assert "@ApiApplication()" in file.read_text()
        check(sdk, file)
        with session(binary, root) as client:
            assert not client.update(file, opening=True), client.notifications
            assert client.update(file, 2, BAD), client.notifications
            assert not client.update(file, 3, file.read_text()), client.notifications
        assert all(p["uri"] == file.as_uri() for p in client.notifications), client.notifications
    print("#56 CLI rejection at src/main.nx:4:31, import only, API, overlays, HTTP template, web and web-pg OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--issue", choices=["50", "56"])
    parser.add_argument("--require-daemon", action="store_true",
                        help="make any single-shot retry fail in a disposable SDK copy")
    args = parser.parse_args()
    signal.alarm(120)
    with TemporaryDirectory() as work:
        sdk = args.sdk.resolve()
        if args.require_daemon:
            assert os.environ.get("NAXUS_DAEMON") in ("fresh", "reuse")
            sdk = shutil.copytree(sdk, Path(work).resolve()/"sdk")
            editor = sdk/"bin/naxus-editor"
            assert editor.is_file() and not editor.is_symlink()
            editor.write_text('#!/bin/sh\necho retry >> "${0%/*}/attempts"\nexit 97\n')
            editor.chmod(0o700)
        for number, test in [("50", isolation), ("56", availability)]:
            if args.issue in (None, number):
                with TemporaryDirectory() as tmp:
                    test(sdk, Path(tmp).resolve())
        if args.require_daemon:
            assert not (sdk/"bin/attempts").exists(), "unexpected single-shot retry"
            print(os.environ["NAXUS_DAEMON"], "passed without single-shot fallback")
