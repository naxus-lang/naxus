"""Exercise HttpClient and the article app's real load handler in Chrome."""
import argparse
from http.server import HTTPServer
import json
import os
from pathlib import Path
import runpy
import shutil
from tempfile import TemporaryDirectory
from threading import Thread

from js_browser import PROFILES, cli

HERE = Path(__file__).resolve().parent
DEV = runpy.run_path(str(HERE / "test-dev.py"))
Fixture = runpy.run_path(str(HERE / "test-browser.py"))["Fixture"]
INVALID = ("", ".", "..", "\ud800", "\udfff")
VALID = {
    "a.b": "a.b", "...": "...", "A/B": "A%2FB", " ": "%20",
    "日本語": "%E6%97%A5%E6%9C%AC%E8%AA%9E", "%2E": "%252E",
}


def prepare(app):
    shutil.copytree(HERE.parents[1] / "examples/article-app", app,
                    ignore=shutil.ignore_patterns("out", ".naxus"))
    # The router normalizes or rejects some inputs before the component runs.
    # Expose raw UTF-16 via the template and read the public SDK results separately.
    folder = app / "features/article"
    template = folder / "article.html"
    template.write_text('''<input id="slug" [(value)]="slug">
<button id="segment" (click)="inspectSegment()">segment</button>
<button id="query" (click)="inspectQuery()">query</button>
''' + template.read_text())
    source = folder / "article-component.nx"
    source.write_text(source.read_text().replace("  load(): void {", '''  inspectSegment(): void { this.message = this.http.segment(this.slug); }
  inspectQuery(): void { this.message = this.http.queryPart(this.slug); }

  load(): void {'''))


def exercise(ev):
    status = 'document.querySelector("[role=status]")?.textContent'
    reload = 'document.querySelector("main button:last-child")'
    DEV["until"](lambda: ev(status) == "記事が見つかりません")
    # Forward each fetch unchanged, including relative URLs, to the loopback fixture.
    ev("""window.sent = [];
        const send = window.fetch;
        window.fetch = (url, options) => {
          sent.push([url, new URL(url, location.href).pathname]);
          return send(url, options);
        }; void 0""")

    def enter(value):
        ev('''(() => { const input = document.querySelector("#slug");
            input.value = %s; input.dispatchEvent(new Event("input")); })()''' % json.dumps(value))
        assert ev('document.querySelector("main h1").textContent === ' + json.dumps(value))

    for value in (*INVALID, *VALID):
        enter(value)
        ev('document.querySelector("#segment").click()')
        assert ev(status) == VALID.get(value, ""), repr(value)
        ev(reload + ".click()")
        if value in INVALID:
            assert ev(status) == "記事の識別子を確認してください", repr(value)
            expected = []
        else:
            DEV["until"](lambda: ev(status) == "記事が見つかりません")
            path = "/api/articles/" + VALID[value]
            expected = [[path, path]]
        assert ev(reload + ".disabled") is False
        assert ev("sent.splice(0)") == expected, repr(value)

    for value in ("", ".", "..", *VALID, "a.b +&=#"):
        enter(value)
        ev('document.querySelector("#query").click()')
        result = ev(f'new URL("/?key=" + {status}, location.href).searchParams.get("key")')
        assert result == value, (result, value)
    assert ev("sent") == []


def check(sdk, chrome):
    with TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Fixture) as server:
        app = Path(tmp).resolve() / "app"
        prepare(app)
        cli(sdk, app, "check")
        route = "/articles/start"
        origin = f"http://127.0.0.1:{server.server_port}"
        for profile, flags in PROFILES:
            cli(sdk, app, "build", *flags)
            module = f"/out/{profile}/main.mjs"
            server.files = {
                route: ("text/html", (app / "index.html").read_bytes().replace(b"/debug/", f"/{profile}/".encode())),
                module: ("text/javascript", (app / module[1:]).read_bytes()),
            }
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                with DEV["tab"](chrome, app.parent / profile, origin + route) as ev:
                    exercise(ev)
            finally:
                server.shutdown()
                worker.join()
            print(profile, "article: no invalid sends, encoded paths and query round trips OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    args = parser.parse_args()
    check(args.sdk.resolve(), args.chrome)
