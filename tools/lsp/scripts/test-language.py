"""Exercise SDK language queries via stdio. Keep former diagnostic expectations separate from CLI parity."""
import argparse
from pathlib import Path
import shutil
import signal
import subprocess
from urllib.parse import unquote, urlsplit
from tempfile import TemporaryDirectory

from language_cases import cases, COMPILER, EXAMPLES
from lsp_client import position, session


def completions(sdk, root):
    checks = [
        ("Http.", "ok"), ("Sse.", "event"),
        ("Task.", "yield sleep race allSettled readLinesAsync listenAsync connectTlsAsync acceptTlsAsync readBytesAsync closeSocket"),
        ("Thread.", "scope"), ("MemoryOrder.", "Acquire"), ("Parallel.", "invoke"),
        ("Fields.", "map"), ("Field.", "index"),
        ("Observable.", "combineLatest"), ("Overflow.", "DropOldest"),
        ("let s = new Subject<int>(); s.", "subscribe nextFrom"),
        ("let o: Observable<int> = s; o.", "mergeMap switchMap debounce toAsyncStream"),
        ("let sub = s.subscribe(x => console.log(x)); sub.", "unsubscribe"),
        ("let sub = s.subscribeAsync(x => this.save(x)); sub.", "join"),
        ("let sub: Subscription = s.subscribe(x => this.f(x)); sub.", "unsubscribeAsync"),
        ("let q = new Channel<int>(2); q.", "receive"),
        ("let a = new Atomic<int>(1); a.", "compareExchange"),
        ("let m = new Mutex<int>(1); m.", "withLock"),
        ("let p = new ThreadPool(2); p.", "sum"),
    ]
    inputs = [("class App { run() { "+prefix+"|(); } }", expected, False)
              for prefix, expected in checks]
    for ty, want in [("HttpOptions", "bind"), ("HttpsOptions", "tls"), ("HttpRequest", "signal"),
                     ("HttpServer", "listen"), ("WebSocketBinary", "bytes"),
                     ("WebSocketConnection", "messages sendBytes binaryMessages")]:
        inputs.append(("class App { constructor(private x: "+ty+") {} run() { this.x.|(); } }",
                       want, False))
    for start, want in [("Arena.with(a => { a.", "list map object withFrame"),
                        ("Pool.with<Row>(2, p => { p.", "insert get has remove"),
                        ("Thread.scope(s => { s.", "spawn spawnMut spawnOwned")]:
        inputs.append(("class App { run() { "+start+"|(); }); } }", want, True))
    inputs.append(("class App { run() { Arena.with(a => {}); a.|(); } }", "", True))
    inputs.append(("class App { f(p:| int) {} }", "Ref MutRef Ptr NativeHandle CInt CStr Task", False))
    # M32 removed providers registration. An array literal must not suggest
    # the retired factories. Positive replacements are in test-analysis.py.
    inputs.append(("class App { run() { let x = new Config { providers: [|1] }; } }", "", False))
    for ty in ("Ref<Position>", "MutRef<Position>", "PositionView"):
        inputs.append(("import { Position } from './position.nx';\n"
                       "import { PositionView } from './position-view.nx';\n"
                       "class App { f(v: "+ty+") { v.|point; } }",
                       "point title data count" if ty == "PositionView" else "x y", True))
    inputs.append(("import { Position } from './position.nx';\n"
                   "class App { f(xs: List<Position>) { let p = &xs[0]; p.|x; } }", "x y", True))
    for ty, expected in [("Row", "id position active"), ("Box<Vector>", "item id")]:
        inputs.append(("import { Row } from './row.nx'; import { Vector } from './vector.nx'; "
                       "import { Box } from './box.nx'; class App { run() { "
                       'console.log("𐐀", offsetOf<'+ty+'>("|id")); } }', expected, True))
    for name in ("layout", "views"):
        for fixture in (COMPILER/"examples"/name).glob("*.nx"):
            if fixture.name != "main.nx":
                shutil.copyfile(fixture, root/fixture.name)
    app = root/"main.nx"
    app.write_text("class App { run() { return 0.0; } }")
    failures = []
    with session(sdk/"bin/naxus-lsp", root) as client:
        assert not client.update(app, opening=True)
        for version, (pattern, expected, exact) in enumerate(inputs, 2):
            source = pattern.replace("|", "")
            client.send("textDocument/didChange", dict(textDocument=dict(uri=app.as_uri(), version=version),
                                                       contentChanges=[dict(text=source)]))
            items = client.query("completion", app, source, pattern) or []
            labels = [item["label"] for item in items]
            if exact and labels != expected.split() or not set(expected.split()) <= set(labels):
                failures.append((pattern, expected, labels))
            assert not set(labels).intersection(("provideHttp", "providePostgres"))
    assert not failures, failures
    print(f"SDK member and type completions: {len(inputs)} inputs OK")


def suite(sdk, root, gaps):
    src = root/"src"
    src.mkdir()
    (src/"main.nx").write_text("class App { run() { return 0.0; } }")
    (src/"store.nx").write_text("class Store { private n: int; get(): int {return this.n;} }")
    manifest = root/"naxus.toml"
    settings = 'name="app"\nversion="1"\n[paths]\n"@app"="src"\n'
    manifest.write_text(settings)
    test = src/"store.test.nx"
    source = """import { Test, Expect } from '@naxus/test';
import { Store } from '@app/store';
class StoreTest {constructor(private store: Store) {}
@Test() gets() {Expect.equal(this.store.get(), 0);} }"""
    test.write_text(source)
    with session(sdk/"bin/naxus-lsp", root) as client:
        assert not client.update(test, opening=True)
        private = client.update(test, 2, source.replace("store.get()", "store.n"))
        if not any(d["range"]["start"]["line"] == 3 and "Store.n" in d["message"] for d in private):
            gaps.append("suite-private")
        manifest.write_text(settings.replace('"src"', '"."'))
        missing = client.update(test, 3, source)
        assert any(d["range"]["start"]["line"] == 1 and "@app/store" in d["message"] for d in missing), missing
        manifest.write_text(settings)
        assert not client.update(test, 4, source)


def diagnostics(sdk, root, gaps):
    app = root/"main.nx"
    for name, text in cases(root):
        app.write_text(text)
        result = subprocess.run([sdk/"bin/naxus", "check", app], cwd=root, capture_output=True, text=True)
        assert result.returncode in (0, 1), result
        with session(sdk/"bin/naxus-lsp", root) as client:
            client.update(app, opening=True)
            if result.returncode:
                fields = result.stdout.splitlines()
                if fields[0] == "parse":
                    file, point, message = app, position(text[:int(fields[1])]), "Naxus parse error"
                else:
                    path, line, col, message = fields[:4]
                    file = Path(path)
                    prefix = file.read_text().splitlines()[int(line)-1][:int(col)-1]
                    point = dict(line=int(line)-1, character=position(prefix)["character"])
                issues = client.wait(file, 1 if file == app else None)
                assert len(issues) == 1, (name, issues)
                issue = issues[0]
                assert issue["message"] == message and issue["range"]["start"] == point, (name, issue, result)
                assert issue["severity"] == 1, (name, issue)
                assert all(not d for u, d in client.diagnostics.items() if u != file.as_uri())
        if not result.returncode:
            # A warning on an imported file can arrive after the open document's
            # empty report. Check the complete session before matching it below.
            reports = [d for items in client.diagnostics.values() for d in items]
            assert not reports or (name == "warning" and len(reports) == 1
                                   and reports[0]["severity"] == 2), (name, client.diagnostics)
        if not expected(name, text, client.diagnostics, app):
            print(name, "check:", result.stdout.strip().replace(str(root), "").splitlines())
            gaps.append(name)
    print("CLI vs stdio diagnostic URI, reason, severity and UTF-16 position OK")


def expected(name, text, reports, app):
    """Preserve language expectations independently of whatever check currently emits."""
    errors = [(Path(unquote(urlsplit(path).path)).name, issue) for path, items in reports.items() for issue in items]
    if name in ("handle-ok", "ffi", "ffi-min", "ffi-max", "width-alias", "width-wide"):
        return not errors
    if len(errors) != 1:
        return False
    file, issue = errors[0]
    line = issue["range"]["start"]["line"] + 1
    message = issue["message"]
    if name == "warning":
        return (reports.get((app.parent/"service.nx").as_uri()) == [issue]
                and issue["severity"] == 2)
    if issue["severity"] != 1:
        return False
    if name == "imported":
        return file == "service.nx" and "int" in message and issue["range"]["start"] == position(
            (app.parent/file).read_text().split("let x")[0])
    if name == "di":
        return file == "service.nx" and line == 3 and "App -> Service -> Store" in message
    if name.startswith("handle-"):
        target, reason = {"handle-move": ("main.nx", "moved"), "handle-type": ("pair.nx", "NativeHandle<Other>"),
                          "handle-drop": ("pair.nx", "direct"), "handle-release": ("test-ffi.nx", "release")}[name]
        return file == target and reason in message
    if file != "main.nx":
        return False
    point = issue["range"]["start"]
    if name == "ffi-type":
        return (point == position(text.split("probe(")[0])
                and message == "C argument type mismatch u32 expected int")
    if name in ("ffi-underflow", "ffi-overflow"):
        return (point == position(text[:text.index("probe(") + len("probe(")])
                and message == "integer literal out of range for int")
    if name in ("width-overflow", "width-underflow"):
        return (point == position(text[:text.index("let n=") + len("let n=")])
                and message == "integer literal out of range for int")
    if name.startswith("string-"):
        if point != position(text.split(name[7:])[0]):
            return False
        if message.startswith("unsupported string call"):
            return False
    if name.startswith("enum-"):
        marker = ("match", "Title(_)", "Unknown", "Title")[int(name[-1])]
        if point != position(text.split(marker)[0]):
            return False
    if name.startswith("generic-same"):
        if point != dict(line=5, character=22):
            return False
        if "u8" in name and not ("u8" in message and "int" in message):
            return False
    if name == "generic-empty()" and point != dict(line=5, character=22):
        return False
    reasons = {
        "string-substring(0, 4)": (2, "範囲外"), "string-scalarIndex(true)": (2, "int"),
        "string-indexOf(0)": (2, "string"), "enum-0": (3, "Title"), "enum-1": (3, "duplicate match"),
        "enum-2": (3, "unknown variant"), "enum-3": (3, "string"),
        "generic-same(u8(1), 2)": (6, "generic argument type mismatch"),
        "generic-same<int,int>(1, 2)": (6, "type argument"), "generic-empty()": (6, "explicit"),
        "generic-add(true)": (4, "main.nx:6:23"), "array-0": (2, "一致しません"), "array-1": (2, "mixed array"),
        "array-2": (2, "範囲外"), "array-3": (2, "borrow"), "loans": (3, "2:"),
        "observable": (1, "Observable"), "parse": (1, "parse"), "nullable": (7, "nullable"),
        "effect": (3, "NX2620 remove @Requires"),
    }
    row, reason = reasons[name]
    return line == row and reason in message


def examples(sdk, root, gaps):
    # Do not let compiler/naxus.toml cause every example to analyze compiler/src/main.nx.
    shutil.copytree(COMPILER/"examples", root/"examples")
    shutil.copytree(COMPILER/"scripts/ffi", root/"scripts/ffi")
    for folder in [root/"examples"/name for name in EXAMPLES] + [root/"scripts/ffi"]:
        file = folder/"main.nx"
        with session(sdk/"bin/naxus-lsp", root) as client:
            client.update(file, opening=True)
        errors = [d for d in client.notifications if d["diagnostics"]]
        result = subprocess.run([sdk/"bin/naxus", "check", file], cwd=folder,
                                capture_output=True, text=True, timeout=30)
        if errors:
            path, line, column, message = result.stdout.splitlines()
            assert result.returncode == 1 and len(errors) == 1 and errors[0]["uri"] == Path(path).as_uri(), result
            issue, = errors[0]["diagnostics"]
            prefix = Path(path).read_text().splitlines()[int(line)-1][:int(column)-1]
            assert issue["range"]["start"] == dict(line=int(line)-1, character=position(prefix)["character"])
            assert issue["message"] == message and issue["severity"] == 1
            print(folder.name, "check:", message)
            gaps.append(str(folder.relative_to(root)))
        else:
            assert not result.returncode, result
    print(f"Checked {len(EXAMPLES)+1} standalone example projects")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--completions", action="store_true")
    args = parser.parse_args()
    sdk = args.sdk.resolve()
    signal.alarm(120)
    gaps = []
    with TemporaryDirectory() as tmp:
        completions(sdk, Path(tmp).resolve())
    if not args.completions:
        for test in (examples, suite, diagnostics):
            with TemporaryDirectory() as tmp:
                test(sdk, Path(tmp).resolve(), gaps)
        if gaps:
            raise SystemExit(f"Unmet prior language expectations ({len(gaps)}): {', '.join(gaps)}")
