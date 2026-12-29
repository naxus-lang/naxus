"""Exercise #50, #51 and #56 together through the installed stdio server."""
from importlib import import_module
import os
from pathlib import Path
import select
import shutil
import signal
import sys
from tempfile import TemporaryDirectory

from lsp_client import position, session

cases = import_module("test-analysis")


def instrument(sdk, root):
    # Keep the installed SDK intact. The launchers in this private copy only
    # record starts and hold one real response until the client reopens a file.
    binary = shutil.copytree(sdk, root / "sdk") / "bin"
    for name, script in (
        ("naxus-daemon", r'''
printf '%s %s\n' "$$" "$*" >> "$dir/workers"
exec "$dir/naxus-daemon.real" "$@"
'''),
        ("naxus-editor", r'''
printf '%s %s\n' "$3" "$2" >> "$dir/singles"
if [ "$3" = diagnostics ] && [ -f "$dir/hold" ] && [ "$2" = "$(cat "$dir/hold")" ]; then
    "$dir/naxus-editor.real" "$@" > "$dir/result"
    status=$?
    echo "$status" > "$dir/ready"
    read -r reply < "$dir/resume"
    cat "$dir/result"
    exit "$status"
fi
exec "$dir/naxus-editor.real" "$@"
'''),
    ):
        tool = binary / name
        tool.rename(binary / (name + ".real"))
        tool.write_text('#!/bin/sh\ndir=${0%/*}\n' + script)
        tool.chmod(0o700)
    for pipe in ("ready", "resume"):
        os.mkfifo(binary / pipe)
    return binary


def navigation(client, app):
    locations = client.query("definition", app, cases.PROBE, "value.i|d")
    source = app.with_name("blue.nx")
    prefix = source.read_text().split("id")[0]
    assert locations == [dict(uri=source.as_uri(), range=dict(
        start=position(prefix), end=position(prefix + "id")))], locations
    items = client.query("completion", app, cases.PROBE, "value.|id") or []
    labels = sorted(item["label"] for item in items)
    assert "blueField" in labels and "redField" not in labels, labels
    return locations, labels


def stop_worker(workers, mode, count):
    # Only interrupt a child of this test server after receiving its reply.
    # No request is in flight and the server still owns the worker.
    starts = workers.read_text().splitlines()
    assert len(starts) == count, starts
    pid, flags = starts[0].split(" ", 1)
    assert flags == ("--reuse" if mode == "reuse" else ""), starts
    assert int(pid) > 1
    os.kill(int(pid), signal.SIGKILL)


def retry(sdk, binary, root, mode):
    app = root / "B/app.nx"
    workers, singles = binary / "workers", binary / "singles"
    workers.write_text("")
    singles.write_text("")
    # Supply a working alternative: choosing it after a failure must be visible.
    env = dict(os.environ, NAXUS_DAEMON=mode, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"),
               PATH=str(sdk / "bin") + os.pathsep + os.environ["PATH"])
    with session(binary / "naxus-lsp", root, [root / "C", app.parent, root / "A"], env=env) as client:
        assert not client.update(app, opening=True)
        if mode != "off":
            assert not singles.read_text()
            stop_worker(workers, mode, 1)
        singles.write_text("")
        issue, = client.update(app, 2, cases.CLI)
        assert issue["message"] == cases.UNAVAILABLE, issue
        assert singles.read_text().splitlines() == [f"diagnostics {app}"], singles.read_text()
        assert not client.update(app, 3, cases.PROBE)
        navigation(client, app)
        if mode != "off":
            assert singles.read_text().splitlines() == [f"diagnostics {app}"], singles.read_text()
            assert len(workers.read_text().splitlines()) == 2
        # Even a running worker must not mask a missing editor.
        (binary / "naxus-editor").unlink()
        issue, = client.update(app, 4, cases.CLI)
        assert "Naxus analyzer:" in issue["message"] and "naxus-editor" in issue["message"], issue
        for method in ("definition", "completion"):
            error = client.send("textDocument/" + method, dict(
                textDocument=dict(uri=app.as_uri()), position=dict(line=0, character=9)), True, True)
            assert "Naxus analyzer:" in error["message"], error


def exercise(binary, root, folders, app, mode, late):
    other = root / "other/main.nx"
    workers, singles = binary / "workers", binary / "singles"
    workers.write_text("")
    singles.write_text("")
    closing = late == "close"
    held = other if closing else app
    valid = cases.PROBE
    invalid = cases.CLI
    old, new = (invalid, valid) if late == "error" else (valid, invalid)
    version = 1 if closing else 2
    doc = dict(uri=app.as_uri())
    env = dict(os.environ, NAXUS_DAEMON=mode)
    with session(binary / "naxus-lsp", root, folders, env=env) as client:
        # One worker per directory. Open the directory to be interrupted first.
        initial = {}
        for path in (held, app if closing else other):
            initial[path] = client.update(path, 1, new if path == app else None, opening=True)
        error, = initial[other]
        assert "parse" in error["message"], error
        if new == invalid:
            issue, = initial[app]
            prefix = invalid[:invalid.rindex("HttpServer")]
            assert issue["severity"] == 1 and issue["message"] == cases.UNAVAILABLE, issue
            assert issue["range"] == dict(start=position(prefix), end=position(prefix + "H")), issue
        else:
            assert not initial[app], initial

        if mode != "off":
            assert not singles.read_text(), "retried a normal language result"
            stop_worker(workers, mode, 2)
        else:
            assert not workers.read_text()
        singles.write_text("")
        (binary / "hold").write_text(str(held))
        before = len(client.notifications)
        client.diagnostics.pop(app.as_uri())
        if closing:
            client.send("textDocument/didClose", dict(textDocument=doc))
        else:
            client.send("textDocument/didChange", dict(
                textDocument=dict(doc, version=version), contentChanges=[dict(text=old)]))

        # Wait for the real editor, regardless of scan order. For a close,
        # the scan of the remaining file holds back the unversioned clear.
        with os.fdopen(os.open(binary / "ready", os.O_RDWR), "r") as ready:
            assert select.select([ready], [], [], 10)[0], (late, singles.read_text())
            status = int(ready.readline())
        (binary / "hold").unlink()
        try:
            assert status == (0 if late == "clear" else 1), (late, status)
            if late == "error":
                assert cases.UNAVAILABLE in (binary / "result").read_text()
            if not closing:
                client.send("textDocument/didClose", dict(textDocument=doc))
            client.send("textDocument/didOpen", dict(
                textDocument=dict(doc, languageId="naxus", version=version, text=new)))
            # A request after didOpen fences the edit while the older scan
            # is blocked. The new diagnostic pass is serialized behind it.
            client.query("definition", app, new, "class A|pp")
        finally:
            (binary / "resume").write_text("release\n")
        assert client.wait(app, version) == initial[app], client.notifications
        assert not client.update(app, version + 1, valid)
        target = navigation(client, app)
        assert app.read_text() == valid
        if mode != "off":
            assert singles.read_text().splitlines() == [f"diagnostics {held}"], singles.read_text()
            assert len(workers.read_text().splitlines()) == 3, workers.read_text()
        assert not client.update(app, None)
    reports = [(p["uri"], p.get("version"), p["diagnostics"]) for p in client.notifications]
    assert before == 2 and reports[before:] == [
        (app.as_uri(), version, initial[app]),
        (app.as_uri(), version + 1, []),
        (app.as_uri(), None, []),
    ], reports
    return target, reports


def check(sdk, root, mode):
    cases.setup(root)
    binary = instrument(sdk, root)
    for folder in "BE":
        app = root / folder / "app.nx"
        for late in ("error", "clear", "close"):
            baseline = exercise(binary, root, [], app, mode, late)
            for order in ("ABC", "CBA"):
                actual = exercise(binary, root, [root / name for name in order], app, mode, late)
                assert actual == baseline, (folder, order, late, actual, baseline)
    retry(sdk, binary, root, mode)
    print(f"#106 {mode}: 18 standalone/ABC/CBA delayed errors, clears and closes, "
          "editor selection and missing editor OK")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    signal.alarm(90)
    with TemporaryDirectory() as tmp:
        check(Path(sys.argv[1]).resolve(), Path(tmp).resolve(), os.environ.get("NAXUS_DAEMON", "off"))
