"""Compare Native snapshots with the same inputs and oracle as the #139 CSR tests."""
import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import runpy
import shutil
import socket
import subprocess
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
WEB = runpy.run_path(str(HERE / 'test-web-screens.py'))
FIXTURE = HERE / "fixtures/component-instances"
STEPS = json.loads((FIXTURE / "steps.json").read_text())
TABLE = """import { Routes } from '@naxus/router/routes';
import { RenderMode } from '@naxus/router/render-mode';
import { Board } from './board.nx';
@Routes({ pages: [ { path: "/", component: Board, render: RenderMode.Server } ] })
class AppRoutes {}
"""
# The caller supplies public display values. No DOM, callbacks or HTTP client
# in the Native input. Reuse the real City type from the component fixture.
CALLER = """import { ServerViews } from './server-views.nx';
import { City } from './city.nx';
import { Process } from '@naxus/process/process';

class App {
  constructor(private views: ServerViews, private process: Process) {}

  run() {
    let args = this.process.args();
    let offset = 0;
    for (; offset < args.length(); offset = offset + 31) {
      let visible = false; if (args[offset] == "1") { visible = true; }
%s
      console.log(this.views.renderPage0(visible,
        queryL, answerL, citiesL, draftL, countL, pairsL, aL, acL, bL, bcL,
        queryR, answerR, citiesR, draftR, countR, pairsR, aR, acR, bR, bcR));
    }
    return 0.0;
  }
}
"""
SIDE = """      let startX = offset + N;
      let queryX = args[startX];
      let answerX = args[startX + 1].codePointAt(0) - 48;
      let pairsX = false; if (args[startX + 2] == "1") { pairsX = true; }
      let citiesX = new List<City> {};
      let draftX = new List<string> {};
      let countX = new List<int> {};
      let aX = new List<string> {};
      let acX = new List<int> {};
      let bX = new List<string> {};
      let bcX = new List<int> {};
      for (let jX = startX + 3; jX < startX + 11; jX = jX + 4) {
        if (args[jX] != "") {
          citiesX.add(new City { id: args[jX].codePointAt(0) - 48, name: args[jX + 1] });
          if (queryX != "missing") { draftX.add(args[jX + 2]); }
          countX.add(args[jX + 3].codePointAt(0) - 48);
        }
      }
      if (pairsX) {
        aX.add(args[startX + 11]);
        acX.add(args[startX + 12].codePointAt(0) - 48);
        bX.add(args[startX + 13]);
        bcX.add(args[startX + 14].codePointAt(0) - 48);
      }"""


class Snapshot(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.values, self.keys, self.inputs, self.nodes = [], [], [], []
        self.stack = []
        self.feed(text)
        self.close()
        assert not self.stack

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "template":
            if "data-nx-route" in fields:
                assert fields["data-nx-route"] == "0" and "data-nx-dynamic" in fields
                self.version = fields["data-nx-version"]
            elif "data-nx-row" in fields:
                self.stack.append((fields["data-nx-row"], fields["data-nx-key"]))
        if tag == "app-search":
            self.values.append(["", []])
        if tag == "app-row":
            self.keys.append((self.values[-1][0], tuple(self.stack), fields["data-nx-site"]))
            self.inputs.append([v for k, v in attrs if k.startswith("data-nx-in-")])
            self.values[-1][1].append([])
        if tag == "input":
            values = self.values[-1][1]
            target = values[-1] if self.stack else values
            target.append(fields["value"])
            self.nodes.append((self.values[-1][0], tuple(self.stack), fields["data-nx-node"]))
        self.tag = tag

    def handle_endtag(self, tag):
        self.tag = None

    def handle_comment(self, text):
        if text == "/nx-row":
            self.stack.pop()

    def handle_data(self, text):
        if self.tag == "h1":
            self.values[-1][0] = text
        if self.tag == "p" and text.isdecimal():
            values = self.values[-1][1]
            target = values[-1] if self.stack else values
            target.append(int(text))


def snapshots():
    for case, groups in STEPS["cases"].items():
        states = {}
        cities = {"L": [1, 2], "R": [1, 2]}
        for group in groups:
            for step in STEPS[group]:
                action = step["action"]
                side, _, operation = action.partition(".")
                if operation == "drop":
                    cities[side] = cities[side][:1]
                if operation == "clear":
                    cities[side] = []
                if operation == "restore":
                    cities[side].append(1)
                if operation == "reverse":
                    cities[side].reverse()
                if action in ("open", "recreateAtDelivery"):
                    cities["L"] = [1, 2]
                states.update({k: step[k] for k in ("L", "R") if k in step})
                values = [[k, states[k]] for k in ("L", "R") if states[k] is not None]
                args = [str(int(states["L"] is not None))]
                bindings = []
                for k in ("L", "R"):
                    value = states[k] or ["", 0]
                    fields = [value[0], str(value[1]), "1" if len(value) == 5 else "0"]
                    if states[k]:
                        for key, (draft, count) in zip(cities[k], value[2:]):
                            name = "京都" if key == 2 else "東京"
                            if k == "L" and value[2][0] == "東京駅":
                                name = "東京駅"
                            fields += [str(key), name, draft, str(count)]
                            bindings.append([k, name])
                    fields += [""] * (11 - len(fields))
                    if len(value) == 5:
                        for label, (draft, count) in zip("AB", value[3:]):
                            fields += [draft, str(count)]
                            bindings.append([label, name])
                    args += fields + [""] * (15 - len(fields))
                yield case, action, args, values, bindings


def siblings(sdk, root):
    run = WEB["run"]
    web, native = root / "article", root / "siblings"
    src = WEB["fixture"](web)
    shutil.copytree(HERE / "fixtures/hydration/article", src, dirs_exist_ok=True)
    (src / "main.nx").write_text(WEB["ROUTED"])
    (src / "app-routes.nx").write_text(
        TABLE.replace("Board", "ArticleComponent").replace("board.nx", "article-component.nx"))
    (src / "shell.html").write_text("<router-outlet></router-outlet>")
    page = src / "article.html"
    original = page.read_text()
    page.write_text(original + "<app-comments></app-comments>"
                    '@if (query == "東京") { <p>Capital</p> } @else { <p>Other</p> }'
                    '<span>{{ query != "東京" }}</span>')
    native.mkdir()
    (native / "naxus.toml").write_text(WEB["MANIFEST"])
    program = run(sdk, web, "check", "--ssr-source")
    (native / "server-views.nx").write_text(program)
    (native / "main.nx").write_text("""import { ServerViews } from './server-views.nx';
class App {
  constructor(private views: ServerViews) {}
  run() {
    console.log(this.views.renderPage0("東京", "左<&", "右"));
    console.log(this.views.renderPage0("京都", "左<&", "右"));
    return 0.0;
  }
}
""")
    stamp = re.search(r'data-nx-version="([a-f0-9]{64})"', program)[1]
    results = []
    for profile, flags in (("debug", []), ("release", ["--release"])):
        run(sdk, web, "build", *flags)
        assert stamp in (web / "out" / profile / "main.mjs").read_text()
        run(sdk, native, "build", *flags)
        html, other = subprocess.check_output([native / "out" / profile / "demo"], text=True).splitlines()
        assert "<p>Capital</p>" in html and "<p>Other</p>" not in html
        assert "<p>Other</p>" in other and "<p>Capital</p>" not in other
        assert "<span><!--nx-->false<!--/nx--></span>" in html
        assert "<span><!--nx-->true<!--/nx--></span>" in other
        assert html.count("<app-comments") == html.count("</app-comments>") == 2
        first, second = html.split("<app-comments")[1:]
        assert "左&lt;&amp;" in first and "右" not in first
        assert "右" in second and "左" not in second
        sites = re.findall(r'<app-comments[^>]*data-nx-site="([^"]+)"', html)
        assert len(set(sites)) == 2
        results.append((html, other))
        print(profile, stamp, "app-comments", sites, flush=True)
    assert results[0] == results[1]
    for text, reason, location in (
        (original + "<pre></pre>", "unsupported element pre", ("7", "2", "3")),
        (original.replace("<input ", '<input type="password" '), "unsupported fixed type", ("2", "18", "4")),
    ):
        page.write_text(text)
        for command in (("check",), ("build",), ("build", "--release")):
            error = run(sdk, web, *command, error=reason).splitlines()
            at = error.index(str(page))
            assert (error[at+1], error[at+2], error[at+5]) == location, error
        print(reason, location, flush=True)


def request_pages(sdk, root):
    # Run the same generated method inside the real HTTP request evaluator.
    # The peer only sends a wire response and inspects anonymous GETs.
    api = runpy.run_path(str(HERE / "test-public-get.py"))
    web, native = root / "labels", root / "listener"
    src = WEB["fixture"](web)
    (src / "main.nx").write_text(WEB["ROUTED"])
    (src / "app-routes.nx").write_text(TABLE)
    (src / "shell.html").write_text("<router-outlet></router-outlet>")
    (src / "board.nx").write_text("""import { City } from './city.nx';
@Component({ templateUrl: "./board.html" })
class Board {
  count: int = 0;
  cities: List<City> = new List<City> {};
}
""")
    (src / "board.html").write_text("""@if (count > 0) { <h1>Places</h1> } @else { <h1>None</h1> }
@if (count >= 2) { <p>Many</p> }
@if (count <= 1) { <p>Few</p> }
@for (city of cities; track city.id) {
  <p>{{ city.name }}</p>
  @if (city.name == "right") { <strong>Selected</strong> }
} @empty { <p>Empty</p> }""")
    shutil.copyfile(FIXTURE / "city.nx", src / "city.nx")
    shutil.copytree(HERE / "fixtures/public-get", native)
    shutil.copyfile(src / "city.nx", native / "city.nx")
    run = WEB["run"]
    source = run(sdk, web, "check", "--ssr-source")
    (native / "server-views.nx").write_text(source)
    (native / "labels.nx").write_text("struct Labels { names: List<string>; }")
    (native / "page-controller.nx").write_text("""import { Controller, Get, HttpResponse } from '@naxus/http';
import { PageData } from './page-data.nx';
import { ServerViews } from './server-views.nx';
import { City } from './city.nx';
import { Labels } from './labels.nx';

@Controller("/test")
class PageController {
  constructor(private data: PageData, private views: ServerViews) {}

  @Get("/health")
  health() { return Http.ok("up"); }

  @Get("/page")
  page() {
    let response = this.data.read("/settings/data");
    if (this.data.success(response) == false) {
      return new HttpResponse { status: 503.0, body: "unavailable", contentType: "text/plain" };
    }
    let result = Json.decode<Labels>(response.substring(1, response.length()));
    if (Json.peekDecodeOk() == false) { return Http.badRequest("invalid"); }
    let rows = new List<City> {};
    for (let i = 0; i < result.names.length(); i = i + 1) {
      rows.add(new City { id: i, name: result.names[i] });
    }
    let html = this.views.renderPage0(rows.length(), rows);
    return new HttpResponse { status: 200.0, body: html, contentType: "text/html" };
  }
}
""")
    for profile, flags in (("debug", []), ("release", ["--release"])):
        run(sdk, native, "build", *flags)
        binary = native / "out" / profile / "public-get"
        with socket.create_server((api["LOCAL"], 0)) as peer:
            peer.settimeout(5)
            with api["listening"](binary, peer.getsockname()[1], "--api-port", {}) as port:
                def receive(conn, upstream, data):
                    api["reply"](upstream, json.dumps({"names": data}).encode())
                    upstream.close()
                    return api["result"](conn)

                with api["exchange"](port, peer, None, page=True) as (a, left):
                    with api["exchange"](port, peer, None, page=True) as (b, right):
                        status, second = receive(b, right, ["right"])
                        assert status == 200 and b"right" in second and b"Few" in second
                        assert second.count(b"<strong>Selected</strong>") == 1
                        assert b"left" not in second and b"Many" not in second
                    status, first = receive(a, left, ["left<&", "end"])
                    assert status == 200 and b"Many" in first and b"Places" in first
                    assert b"right" not in first and b"Few" not in first and b"left&lt;&amp;" in first
                    assert first.count(b"data-nx-row") == 2 and b"Selected" not in first
                with api["exchange"](port, peer, None, page=True) as (aborted, pending):
                    with api["exchange"](port, peer, None, page=True) as (live, active):
                        aborted.close()
                        api["released"](pending, 3)
                        status, doc = receive(live, active, ["still-live"])
                        assert status == 200 and b"still-live" in doc and b"Few" in doc
                with api["exchange"](port, peer, None, page=True) as (conn, request):
                    assert receive(conn, request, [False]) == (400, b"invalid")
                with api["exchange"](port, peer, None, page=True) as (conn, request):
                    api["reply"](request, b'{"names":["private"]}', code=503)
                    request.close()
                    assert api["result"](conn) == (503, b"unavailable")
                assert api["result"](api["browser"](port, "/test/health")) == (200, b"up")
                with api["exchange"](port, peer, None, page=True) as (conn, request):
                    status, empty = receive(conn, request, [])
                    assert status == 200 and b"Empty" in empty and b"None" in empty
                    assert b"data-nx-row" not in empty and b"Places" not in empty
                    assert b"private" not in empty
                api["quiet"](peer)
        print(profile, "request-local lists, anonymous GETs, overlap, cancel and recovery passed", flush=True)


def check(sdk, work):
    app = work / "web"
    run = WEB["run"]
    src = WEB["fixture"](app)
    shutil.copytree(FIXTURE, src, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("main.nx", "naxus.toml", "out", ".naxus"))
    (src / "main.nx").write_text(WEB["ROUTED"])
    (src / "app-routes.nx").write_text(TABLE)
    (src / "shell.html").write_text("<router-outlet></router-outlet>")
    native = work / "native"
    native.mkdir()
    shutil.copyfile(src / "city.nx", native / "city.nx")
    (native / "naxus.toml").write_text(WEB["MANIFEST"])
    sides = [SIDE.replace("X", k).replace("+ N;", f"+ {n};") for k, n in [("L", 1), ("R", 16)]]
    (native / "main.nx").write_text(CALLER % "\n".join(sides))
    program = run(sdk, app, "check", "--ssr-source")
    (native / "server-views.nx").write_text(program)
    frames = list(snapshots())
    assert len(frames) == 86
    version = re.search(r'data-nx-version="([a-f0-9]{64})"', program)[1]
    previous = None
    for profile, flags in (("debug", []), ("release", ["--release"])):
        run(sdk, app, "build", *flags)
        assert version in (app / "out" / profile / "main.mjs").read_text()
        run(sdk, native, "build", *flags)
        exe = native / "out" / profile / "demo"
        docs = subprocess.check_output([exe, *(arg for frame in frames for arg in frame[2])],
                                       text=True, timeout=20).splitlines()
        assert len(docs) == len(frames)
        if previous is not None:
            assert previous == docs
        previous = docs
        for doc, (case, action, args, values, bindings) in zip(docs, frames):
            snap = Snapshot(doc)
            assert snap.values == values, (case, action, snap.values, values)
            assert snap.inputs == bindings, (case, action, snap.inputs, bindings)
            assert snap.version == version and len(set(snap.keys)) == len(snap.keys)
            assert [key[1][-1][1] for key in snap.keys] == [
                "2" if name == "京都" else "1" for _, name in bindings]
            assert len(snap.nodes) == len(values) + len(bindings)
        attack = frames[0][2].copy()
        raw = '日本語&"<b>\'𠮷'
        attack[1] = attack[5] = attack[6] = raw
        page = subprocess.check_output([exe, *attack], text=True)
        assert "<b>" not in page and "&quot;" in page and "&amp;lt;" not in page
        escaped = Snapshot(page)
        assert escaped.values[0][1][0] == escaped.inputs[0][1] == escaped.values[0][1][2][0] == raw
        # A shortened per-placement list cannot borrow a value from a sibling.
        truncated = frames[0][2].copy()
        truncated[1] = "missing"
        assert subprocess.check_output([exe, *truncated], text=True) == "\n"
        print(profile, version, "9 cases, 86 snapshots, input identity and escaping passed", flush=True)

    siblings(sdk, work)
    request_pages(sdk, work)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--keep", type=Path)
    opts = parser.parse_args()
    if opts.keep:
        opts.keep.mkdir()
        check(opts.sdk.resolve(), opts.keep.resolve())
    else:
        with TemporaryDirectory() as root:
            check(opts.sdk.resolve(), Path(root).resolve())
