"""Check the generated row readers, strict decoder and unchanged article app in Chrome."""
import argparse
import csv
from http.server import HTTPServer
import json
import os
from pathlib import Path
import re
import runpy
import shutil
from tempfile import TemporaryDirectory
from threading import Thread

from js_browser import PROFILES, cli

HERE = Path(__file__).resolve().parent
DEV = runpy.run_path(str(HERE / "test-dev.py"))
Fixture = runpy.run_path(str(HERE / "test-browser.py"))["Fixture"]
TYPE_ERROR = "TypeError: Expected JSON integer: version"
PAGE = b"""<!doctype html><meta charset=utf-8>
<button id=send>send</button><button id=inspect>inspect</button>
<script>
const lines = [];
console.log = value => lines.push(String(value));
addEventListener("error", e => lines.push(String(e.error)));
addEventListener("unhandledrejection", e => lines.push(String(e.reason)));
</script><script type=module src="/main.mjs"></script>"""


class Server(Fixture):
    def do_GET(self):
        if self.path == "/rows":
            status, body = self.server.response
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body.encode())
        else:
            super().do_GET()

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.posts.append((self.path, json.loads(raw)))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(article("2" if len(self.server.posts) == 1 else "3.00000000000000001"))


def cases():
    failed = {"syntax", "range", "fraction"}
    with (HERE / "fixtures/json-integer/cases.tsv").open(encoding="utf-8") as f:
        data = list(csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE))
    assert len({row["token"] for row in data}) == len(data) >= 90
    for row in data:
        token = row["token"]
        current, future = row["int_now"], row["int_after_i32"]
        safe = row["http_safe"] == "yes"
        # Keep the old and new accept sets comparable against the same tokens.
        accepted = current not in failed and safe
        after = future not in failed and safe
        if after:
            assert accepted and current == future
        elif accepted:
            assert future == "range"
        if token in ("2147483648", "-2147483649"):
            assert accepted and not after
        current, accepted = future, after
        raw = '{"version":' + token + '}'
        special = {'"5"': "string", "null": "object"}
        malformed = current == "syntax" and token not in special
        kind = "undefined" if malformed else "int" if accepted else special.get(token, "number")
        strict = "invalid" if current in failed else current
        value = current if accepted else None
        yield 200, raw, -1 if malformed else 1, strict, kind, value
        array = '[{"name":"𠮷","version":7.0},' + raw + ']'
        yield 200, array, -1 if malformed else 2, "invalid", kind, value
    for raw in ('', 'null', '7', '[1]', '[[],{}]', '{"version":1}x', '[{"version":1},null]'):
        yield 200, raw, -1, "invalid", "undefined", None
    yield 200, '[]', 0, "invalid", "undefined", None
    yield 200, '{}', 1, "invalid", "undefined", None
    yield 200, '{"version":true}', 1, "invalid", "boolean", None
    yield 200, '{"version":{"source":"42"}}', 1, "invalid", "object", None
    yield 200, '{"version":1,"version":1.00000000000000001}', 1, "invalid", "number", None
    yield 200, r'{"version":1.25,"versi\u006fn":2}', 1, "invalid", "int", "2"
    yield 422, '{"version":1}', -1, "1", "undefined", None
    yield 503, '{', -1, "invalid", "undefined", None
    yield 201, '{"version":0}', 1, "0", "int", "0"


def rows(ev, command, server, reader):
    DEV["until"](lambda: ev("document.readyState === 'complete' && !!document.querySelector('#send')"))

    def click(button, expected):
        ev(f"lines.length = 0; document.getElementById('{button}').click()")
        actual = DEV["until"](lambda: ev(f"lines.length >= {len(expected)} && lines.slice()"))
        assert actual == expected, (expected, actual)

    outside = ["0", "-1", "", "undefined", TYPE_ERROR]
    click("inspect", outside)
    command("Profiler.enable")
    command("Profiler.startPreciseCoverage", callCount=True, detailed=False)

    def reader_calls():
        scripts = command("Profiler.takePreciseCoverage")["result"]["result"]
        return sum(fn["ranges"][0]["count"]
                   for script in scripts if script["url"].endswith("/main.mjs")
                   for fn in script["functions"] if fn["functionName"] == reader)

    for status, body, count, strict, kind, value in cases():
        server.response = status, body
        expected = [str(status), body, str(count)]
        if count > 1:
            expected.extend(["7", "int", "𠮷"])
        expected.extend([strict, kind, kind])
        expected.extend([TYPE_ERROR] if value is None else [value, value])
        click("send", expected)
        click("inspect", outside)
        # The strict read visits one slot for a single object and none for
        # an array. Repeated HTTP reads must not recheck either outcome.
        calls = reader_calls()
        if status == 200 and (count == 2 or body in ('{"version":1}', '{"version":1.25}')):
            expected = 1 if kind in ("string", "object") else 2
            assert calls == expected, (body, calls, expected)
    # Repeated wire objects may share a resolved field within this reply only.
    # A matching prefix, a rounded value or a delimiter inside JSON is not enough.
    first = '{"name":"𠮷","version":7.0}'
    fraction = '{"name":"𠮷","version":7.00000000000000001}'
    tricky = '{"version":8.0,"label":"},{","children":[{},{}]}'
    distinct = ['{"version":' + str(i) + '}' for i in range(48)]
    for parts, result, calls in (
        ([first] * 64, "7", 1),
        ([first, fraction] * 32, None, 2),
        ([first] * 64, "7", 1),
        ([first, tricky] * 32, "8", 2),
        ([first] + distinct, "0", 2),
    ):
        body = "[" + ",".join(parts) + "]"
        server.response = 200, body
        kind = "number" if result is None else "int"
        expected = ["200", body, str(len(parts)), "7", "int", "𠮷", "invalid", kind, kind]
        click("send", expected + ([TYPE_ERROR] if result is None else [result, result]))
        click("inspect", outside)
        assert reader_calls() == calls, parts[:2]

    for last in ("", "{", "null", '{"version":1.}', '[{}]'):
        body = "[" + (first + ",") * 64 + last + "]"
        server.response = 200, body
        click("send", ["200", body, "-1", "invalid", "undefined", "undefined", TYPE_ERROR])
        click("inspect", outside)
    # Cancelling the active ticket must release even a previously resolved value.
    body = "[" + ",".join(['{"name":"𠮷","version":7.0,"cancel":true}'] * 64) + "]"
    server.response = 200, body
    click("send", ["200", body, "64", "7", "int", "𠮷"] + outside)
    click("inspect", outside)
    command("Profiler.stopPreciseCoverage")
    command("Profiler.disable")


def article(token):
    return ('{"slug":"start","title":"T","description":"D","body":"B","version":' + token + '}').encode()


def editor(ev, server):
    status = 'document.querySelector("[role=status]")?.textContent'
    button = 'document.querySelector("main button:last-child")'
    DEV["until"](lambda: ev(status) == "取得できません。接続を確認してください")
    assert ev(button + ".textContent") == "再取得"
    assert ev("document.querySelector('#title') === null") and not server.posts
    server.files["/api/articles/start"] = "application/json", article("1.0")
    ev(button + ".click()")
    DEV["until"](lambda: ev(button + "?.textContent") == "保存")
    ev(button + ".click()")
    DEV["until"](lambda: ev("document.body.innerText.includes('編集中の版 2')"))
    ev(button + ".click()")
    DEV["until"](lambda: ev(button + "?.textContent") == "保存結果を再取得")
    assert ev("document.body.innerText.includes('編集中の版 2')")
    assert [(path, row["version"]) for path, row in server.posts] == [
        ("/api/articles/update", 1), ("/api/articles/update", 2)]


def structure(module):
    # The runtime callback for typed slots must be the very same method
    # used by HttpFields. An independent conversion or an extra copy fails.
    lines = module.splitlines()
    strict = next(line for line in lines if "=nxJsonStrict(" in line)
    reader = re.search(r",(m\d+)\);$", strict).group(1)
    assert module.count(f"function {reader}(") == 1
    assert sum(f"={reader}(" in line for line in lines) == 1
    assert module.count('"fraction"') == 1
    assert "Number.isSafeInteger" not in module and "digits.slice(" not in module
    return reader


def count_only(sdk, root):
    # Neither an import nor row normalization alone needs the decimal reader.
    app = root / "count"
    app.mkdir()
    shutil.copyfile(HERE / "fixtures/http-integer/naxus.toml", app / "naxus.toml")
    (app / "main.nx").write_text("""import { HttpClient } from '@naxus/browser/http-client';
class App {
  private ticket: int;
  constructor(private http: HttpClient) {}
  done(): void { console.log(this.http.count(this.ticket)); }
  request(): void { this.ticket = this.http.request("GET", "/rows", "", this.done); }
  run() {
    this.request();
    return 0.0;
  }
}
""")
    cli(sdk, app, "build", "--release")
    output = (app / "out/release/main.mjs").read_text()
    assert "function nxHttpCount(" in output
    for unused in ('"fraction"', "function nxHttpNumberSource(", "function nxHttpToken(",
                   "function nxHttpInternRows(", "function nxHttpRow(", "function nxJsonStrict("):
        assert unused not in output, unused


def check(sdk, chrome):
    with TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Server) as server:
        root = Path(tmp).resolve()
        count_only(sdk, root)
        probe, app = root / "probe", root / "article"
        shutil.copytree(HERE / "fixtures/http-integer", probe)
        shutil.copytree(HERE.parents[1] / "examples/article-app", app,
                        ignore=shutil.ignore_patterns("out", ".naxus"))
        worker = Thread(target=server.serve_forever)
        worker.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        try:
            for profile, flags in PROFILES:
                cli(sdk, probe, "build", *flags)
                module = (probe / "out" / profile / "main.mjs").read_text()
                reader = structure(module)
                server.files = {"/": ("text/html", PAGE), "/main.mjs": ("text/javascript", module.encode())}
                with DEV["tab"](chrome, root / ("probe-" + profile), origin + "/", commands=True) as (ev, command):
                    rows(ev, command, server, reader)
                cli(sdk, app, "build", *flags)
                route = "/articles/start"
                path = f"/out/{profile}/main.mjs"
                server.posts = []
                server.files = {
                    route: ("text/html", (app / "index.html").read_bytes().replace(b"/debug/", f"/{profile}/".encode())),
                    path: ("text/javascript", (app / path[1:]).read_bytes()),
                    "/api/articles/start": ("application/json", article("1.00000000000000001")),
                }
                with DEV["tab"](chrome, root / ("article-" + profile), origin + route) as ev:
                    editor(ev, server)
                print(profile, len(list(cases())), "HTTP replies + 11 row arrays, scoped errors, shared reader and article save OK")
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    args = parser.parse_args()
    check(args.sdk.resolve(), args.chrome)
