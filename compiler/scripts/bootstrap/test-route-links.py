"""Exercise registered, typed links without modifying the generated module."""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from hashlib import sha256
from pathlib import Path
import runpy
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread

HERE = Path(__file__).resolve().parent
WEB = runpy.run_path(str(HERE / "test-web-screens.py"))
write = WEB["write"]
SHELL = """import { ArticleParams } from './article-params.nx';
@Component({ selector: "app-root", templateUrl: "./shell.html" })
class Shell {
  count: int = 0;
  rows: List<ArticleParams> = new List<ArticleParams> {};
  onInit(): void { this.fill(1); }
  increment(): void { this.count = this.count + 1; }
  fill(start: int): void {
    let rows = new List<ArticleParams> {};
    for (let i = start; i < start + 100; i = i + 1) {
      rows.add(new ArticleParams { id: i });
    }
    this.rows = rows;
  }
}
"""
HTML = """<button (click)="increment()">{{ count }}</button>
<button (click)="fill(1)">Equal</button>
<button (click)="fill(2)">Next</button>
<button (click)="fill(3)">Shadow</button>
@for (row of rows; track row.id) {
  <a [routerLink]="/articles/:id" [routerParams]="row">{{ row.id }}</a>
}
<router-outlet></router-outlet>
"""
ARTICLE = """import { ArticleParams } from './article-params.nx';
import { ActivatedRoute } from '@naxus/router/activated-route';
@Component({ templateUrl: "./article.html" })
class Article {
  value: int = 0;
  constructor(private route: ActivatedRoute) {}
  onInit(): void { this.value = this.route.params.id; }
}
"""
GUARD = """import { RouteSnapshot } from '@naxus/router/route-snapshot';
class ArticleGuard {
  canMatch(route: RouteSnapshot): boolean {
    console.log("article guard");
    return true;
  }
}
"""


def fixture(app, count, *, different=False, guarded=False):
    src = WEB["fixture"](app)
    write(src / "main.nx", WEB["ROUTED"])
    write(src / "shell.nx", SHELL)
    write(src / "shell.html", HTML)
    write(src / "article-params.nx", "struct ArticleParams { id: int; }")
    write(src / "article.nx", ARTICLE)
    write(src / "article.html", "<p>Article {{ value }}</p>")
    write(src / "article-guard.nx", GUARD)
    imports = ["import { Routes } from '@naxus/router/routes';",
               "import { Home } from './home.nx';",
               "import { Article } from './article.nx';",
               "import { ArticleParams } from './article-params.nx';"]
    guard = ""
    if guarded:
        imports.append("import { ArticleGuard } from './article-guard.nx';")
        guard = ", canMatch: [ArticleGuard]"
    pages = ['{ path: "/", component: Home }',
             '{ path: "/articles/:id", component: Article, params: ArticleParams' + guard + ' }']
    for n in range(count - 2):
        component = "Profile" + (str(n) if different else "")
        if different or n == 0:
            imports.append(f"import {{ {component} }} from './{component}.nx';")
            write(src / (component + ".nx"), f'@Component({{ templateUrl: "./{component}.html" }}) class {component} {{}}')
            write(src / (component + ".html"), f"<p>Profile {n}</p>")
        path = "/articles/102" if guarded and not n else f"/profile{n}"
        pages.append(f'{{ path: "{path}", component: {component} }}')
    write(src / "app-routes.nx", "\n".join(imports) + "\n@Routes({ pages: [\n" +
          ",\n".join(pages) + "\n] })\nclass AppRoutes {}\n")


def build(sdk, app, count, mode="release"):
    flags = ["--release"] if mode == "release" else []
    subprocess.run([sdk / "bin/naxus", "build", *flags], cwd=app, check=True, timeout=120)
    out = app / "out" / mode
    module = (out / "main.mjs").read_bytes()
    meta = (app / ".naxus/cache/self" / ("web-" + mode)).read_text()
    tag, index, native, script, mapping, routes, table = meta.split("\n", 6)
    assert tag == "web-v1 " + mode and table.startswith("app-root\n")
    assert script == "main.mjs " + sha256(module).hexdigest()
    assert routes == "routes " + sha256(table.encode()).hexdigest()
    assert native == "native " + sha256((out / "demo").read_bytes()).hexdigest()
    assert index == "index.html " + sha256((app / "index.html").read_bytes()).hexdigest()
    source_map = out / "main.mjs.map"
    assert source_map.is_file() == (mode == "debug")
    assert mapping == "map " + (sha256(source_map.read_bytes()).hexdigest() if mode == "debug" else "-")
    assert table.count("\nroute ") == count, table[:300]
    print(app.name, mode, len(module), sha256(table.encode()).hexdigest(), flush=True)
    return module, table


def incremental(sdk, app):
    """Change only view text, then a competing route. Compare warm and clean output."""
    fixture(app, 3, guarded=True)
    src = app / "src"
    params = src / "article-params.nx"
    params.write_text("struct ArticleParams { id: int; slug: string; }")
    shell = src / "shell.nx"
    shell.write_text(SHELL.replace("i = start; i < start + 100", "i = 1; i < 101").replace(
        "rows.add(new ArticleParams { id: i });", """let slug = "v1";
      if (i == 1) {
        if (start == 2) { slug = "a.b"; }
        if (start == 3) { slug = "fixed"; }
      }
      rows.add(new ArticleParams { id: i, slug: slug });"""))
    table = src / "app-routes.nx"
    for f in (table, src / "shell.html"):
        f.write_text(f.read_text().replace("/articles/:id", "/articles/:slug/:id").replace("/articles/102", "/articles/fixed/1"))
    for mode in ("debug", "release"):
        original = table.read_text()
        view = src / "home.html"
        view.write_text("<p>Child</p>")
        base, routes = build(sdk, app, 3, mode)
        assert build(sdk, app, 3, mode) == (base, routes)
        view.write_text("<p>Edited</p>")
        edited, same = build(sdk, app, 3, mode)
        assert routes == same and base != edited
        table.write_text(original.replace("fixed/1", "other/1"))
        changed, updated = build(sdk, app, 3, mode)
        assert updated != routes and "/articles/other/1" in updated and changed != edited
        WEB["run"](sdk, app, "clean")
        assert build(sdk, app, 3, mode) == (changed, updated)
        table.write_text(original)
        assert build(sdk, app, 3, mode) == (edited, routes)


def prepare(sdk, root):
    for name, count in [("small", 3), ("large", 320), ("distinct", 320), ("guarded", 3)]:
        app = root / name
        fixture(app, count, different=name == "distinct", guarded=name == "guarded")
        build(sdk, app, count)
    incremental(sdk, root / "incremental")


DEV = runpy.run_path(str(HERE / "test-dev.py"))
until = DEV["until"]


@contextmanager
def browser(chrome, work, products, on_event=None):
    """Serve exact compiler products and collect V8 call counts outside timing runs."""
    requests, errors, messages = [], [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            module = self.path.rsplit("/", 1)[-1]
            app = active[0]
            if module.endswith(".mjs"):
                data = (app / "out/release" / module).read_bytes()
                requests.append((app.name, module, sha256(data).hexdigest()))
                mime = "text/javascript"
            elif "." not in module:
                data = (app / "index.html").read_bytes() + b'<script type="module" src="/main.mjs"></script>'
                mime = "text/html"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime + ";charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def observe(msg):
        if on_event:
            on_event(msg)
        if msg["method"] == "Runtime.exceptionThrown":
            errors.append(msg["params"]["exceptionDetails"]["exception"]["description"])
        if msg["method"] == "Runtime.consoleAPICalled":
            messages.extend(a.get("value") for a in msg["params"]["args"])

    active = [None]
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            with DEV["tab"](chrome, work, "about:blank", commands=True, on_event=observe) as (ev, send):
                def command(method, **params):
                    reply = send(method, **params)
                    assert "result" in reply, reply
                    return reply["result"]

                def load(key, url="/"):
                    app = active[0] = products[key]
                    requests.clear()
                    messages.clear()
                    errors.clear()
                    ev("window.oldPage = true")
                    command("Page.navigate", url=f"http://127.0.0.1:{server.server_port}{url}")
                    until(lambda: ev("!window.oldPage && document.readyState==='complete' && !!document.querySelector('p')"))
                    assert requests[0] == (app.name, "main.mjs", sha256((app / "out/release/main.mjs").read_bytes()).hexdigest())
                    assert not errors, errors
                    assert ev("document.querySelectorAll('a').length") == 200

                command("Runtime.enable")
                print(ev("navigator.userAgent"), flush=True)
                yield load, ev, command, requests, messages, errors
        finally:
            server.shutdown()
            thread.join()


def coverage(chrome, work, root, before=False):
    apps = {name: root / name for name in ("small", "large", "distinct", "guarded", "incremental")}
    with browser(chrome, work, apps) as (load, ev, command, requests, messages, errors):
        def counts():
            calls = {f["functionName"]: f["ranges"][0]["count"]
                     for script in command("Profiler.takePreciseCoverage")["result"]
                     if script["url"].endswith("/main.mjs") for f in script["functions"]}
            return [calls.get(key, 0) for key in ("nxHref", "nxMatch")]

        command("Profiler.enable")
        command("Profiler.startPreciseCoverage", callCount=True, detailed=False)
        for name in apps:
            counts()
            load(name)
            first = counts()
            assert first == [200, 201], first
            ev("window.btn = i => document.querySelectorAll('button')[i].click(); btn(0)")
            until(lambda: ev("document.querySelector('button').textContent==='1'"))
            update = counts()
            print(name, "mount", first, "counter", update, flush=True)
            assert update == ([100, 100] if before else [0, 0])
            ev("btn(1)")
            equal = counts()
            assert equal == update, equal
            if name == "incremental":
                ev("window.anchor=document.querySelector('a'); btn(2)")
                until(lambda: ev("anchor.pathname==='/articles/a%2Eb/1'"))
                assert ev("anchor === document.querySelector('a')")
                assert counts() == ([100, 100] if before else [1, 1])
                for _ in range(2):
                    errors.clear()
                    ev("btn(3)")
                    until(lambda: command("Runtime.getIsolateId") and errors)
                    assert len(errors) == 1 and "Shadowed route" in errors[0], errors
                    assert ev("anchor.pathname") == "/articles/a%2Eb/1"
                    assert not messages
                ev("btn(1)")
                until(lambda: ev("anchor.pathname==='/articles/v1/1'"))
                continue
            ev("window.removed=new WeakRef(document.querySelector('a'));btn(2)")
            until(lambda: ev("document.querySelectorAll('a')[99].pathname==='/articles/101'"))
            assert counts() == ([100, 100] if before else [1, 1])
            assert not messages and not errors, (messages, errors)
            assert ev("document.querySelectorAll('a')[100].pathname") == "/articles/1"
            command("Runtime.evaluate", expression="new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))",
                    awaitPromise=True, returnByValue=True)
            for _ in range(3):
                command("HeapProfiler.collectGarbage")
            assert ev("removed.deref()===undefined")
            ev("document.querySelector('a').click()")
            until(lambda: ev("[...document.querySelectorAll('p')].filter(p=>p.textContent==='Article 2').length===2"))
            assert messages == (["article guard"] if name == "guarded" else []), messages
            ev("history.back()")
            until(lambda: ev("location.pathname==='/' && document.querySelector('p').textContent==='Child'"))
            ev("history.forward()")
            until(lambda: ev("location.pathname==='/articles/2' && document.querySelector('p').textContent==='Article 2'"))
            assert not errors, errors
            if name == "guarded":
                ev("btn(3)")
                until(lambda: command("Runtime.getIsolateId") and errors)
                assert len(errors) == 1 and "Shadowed route" in errors[0], errors
        command("Profiler.stopPreciseCoverage")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--save", type=Path)
    parser.add_argument("--chrome", type=Path)
    parser.add_argument("--existing", type=Path)
    parser.add_argument("--before", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        root = args.existing or args.save or Path(folder)
        if not args.existing:
            prepare(args.sdk.resolve(), root)
        if args.chrome:
            coverage(args.chrome, Path(folder) / "profile", root, args.before)
