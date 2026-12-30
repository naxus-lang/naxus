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


def modules(app, mode="release"):
    root = app / "out" / mode / ".naxus-web/public"
    version = (root.parent / ".version").read_text().splitlines()
    assert version[0] == "web-set-v1 " + mode
    listed = {line for line in version if " /public/screen-" in line}
    main = (root / "main.mjs").read_bytes()
    result = {}
    for path in root.glob("screen-*.mjs"):
        content = path.read_bytes()
        digest = sha256(content).hexdigest()
        assert path.name == "screen-" + digest + ".mjs"
        listed.remove(digest + " /public/" + path.name)
        assert digest.encode() in main
        result[path.name] = content
    assert not listed
    return result


def lazy(sdk, root):
    app = root / "distinct"
    src = app / "src"
    entry = app / "out/release/main.mjs"
    base = entry.read_bytes()
    old = modules(app)
    assert len(old) == 320 and b"Profile 317" not in base and b"Article " not in base
    routes = src / "app-routes.nx"
    original = routes.read_text()
    routes.write_text(original.replace("component: Profile317", "component: Profile317, lazy: true"))
    same, table = build(sdk, app, 320)
    assert same == base and old == modules(app)
    shell = src / "shell.nx"
    shell.write_text(SHELL.replace("this.count + 1", "this.count + 2"))
    edited, same_routes = build(sdk, app, 320)
    assert edited != base and same_routes == table and modules(app) == old
    shell.write_text(SHELL)
    profile = src / "Profile317.html"
    text = profile.read_text()
    profile.write_text("<p>Updated 317</p>")
    changed, names = build(sdk, app, 320)
    delta = modules(app)
    assert table == names and changed != base
    assert len(delta) == len(old) and len(delta.keys() & old.keys()) == 319
    assert sum(b"Updated 317" in content for content in delta.values()) == 1
    WEB["run"](sdk, app, "clean")
    assert build(sdk, app, 320) == (changed, table) and modules(app) == delta
    routes.write_text(original)
    profile.write_text(text)
    assert build(sdk, app, 320) == (base, table) and modules(app) == old

    app = root / "grouped"
    fixture(app, 320, different=True)
    routes = app / "src/app-routes.nx"
    pages = routes.read_text()
    pages = pages.replace('"/profile0", component: Profile0', '"/profile0", component: Profile0, lazy: false')
    pages = pages.replace('{ path: "/profile1", component: Profile1 },', '''{ path: "/group", children: [
      { path: "one", component: Profile1, lazy: false },
      { path: "two", component: Profile2, lazy: true }
    ] },''').replace('{ path: "/profile2", component: Profile2 },', '')
    # A real layout must be callable before its child is mounted. One
    # eager sibling joins the parent even when the other child is chosen.
    pages = pages.replace('{ path: "/profile3", component: Profile3 },', """{ path: "/layout", component: Profile3, children: [
      { path: "one", component: Profile4 },
      { path: "two", component: Profile5, lazy: false }
    ] },""").replace('{ path: "/profile4", component: Profile4 },', '')
    write(app / "src/Profile3.nx", WEB["SHELL"].replace('selector: "app-root", ', '')
          .replace("Shell", "Profile3").replace("shell.html", "Profile3.html"))
    write(app / "src/Profile3.html", '<button (click)="increment()">{{ count }}</button><router-outlet></router-outlet>')
    pages = "import { ArticleGuard } from './article-guard.nx';\n" + pages.replace(
        "component: Article,", "component: Article, canMatch: [ArticleGuard],")
    routes.write_text(pages)
    first, table = build(sdk, app, 320)
    original = modules(app)
    assert len(original) == 320
    routes.write_text(pages.replace('"/profile317"', '"/articles/102"'))
    changed, updated = build(sdk, app, 320)
    assert changed != first and updated != table and "/articles/102" in updated
    assert modules(app) == original
    WEB["run"](sdk, app, "clean")
    assert build(sdk, app, 320) == (changed, updated) and modules(app) == original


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
    if (sdk / "packages/@naxus/router/lazy.mjs").is_file():
        lazy(sdk, root)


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
            assembly = app / "out/release/.naxus-web"
            if module.endswith(".mjs"):
                public = assembly / "public" if assembly.exists() else app / "out/release"
                data = (public / module).read_bytes()
                requests.append((app.name, module, sha256(data).hexdigest()))
                mime = "text/javascript"
            elif "." not in module:
                if assembly.exists():
                    data = (assembly / "index.html").read_bytes()
                else:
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
            split = (root / "grouped").is_dir()
            if split:
                assert len(requests) == 2, requests
                assert requests[1][1] in modules(apps[name])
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
            if split:
                assert len(requests) == 2, requests
            ev("document.querySelector('a').click()")
            until(lambda: ev("[...document.querySelectorAll('p')].filter(p=>p.textContent==='Article 2').length===2"))
            assert messages == (["article guard"] if name == "guarded" else []), messages
            ev("history.back()")
            until(lambda: ev("location.pathname==='/' && document.querySelector('p').textContent==='Child'"))
            ev("history.forward()")
            until(lambda: ev("location.pathname==='/articles/2' && document.querySelector('p').textContent==='Article 2'"))
            assert not errors, errors
            if split:
                assert len(requests) == 3 and len(set(requests)) == 3, requests
                assert b"Article " in modules(apps[name])[requests[2][1]]
            if name == "guarded":
                ev("btn(3)")
                until(lambda: command("Runtime.getIsolateId") and errors)
                assert len(errors) == 1 and "Shadowed route" in errors[0], errors
        if split:
            load("distinct", "/profile317")
            assert len(requests) == 2 and ev("document.querySelector('p').textContent") == "Profile 317"
            apps["grouped"] = root / "grouped"
            chunks = modules(apps["grouped"])
            load("grouped", "/layout/one")
            assert len(requests) == 5, requests
            fetched = b"".join(chunks[k] for _, k, _ in requests[1:])
            assert b"Profile 4" in fetched and b"Profile 5" in fetched
            assert ev("[...document.querySelectorAll('p')].map(p=>p.textContent)") == ["Profile 4"] * 2
            counts()
            ev("document.querySelector('router-outlet button').click()")
            until(lambda: ev("document.querySelector('router-outlet button').textContent==='1'"))
            assert ev("[...document.querySelectorAll('router-outlet button')].map(b=>b.textContent)") == ["1", "0"]
            assert counts() == [0, 0] and not messages and not errors and len(requests) == 5
            for path, text, expected in [("/", "Child", 2), ("/group/two", "Profile 2", 3)]:
                load("grouped", path)
                assert ev("document.querySelector('p').textContent") == text
                assert len(requests) == expected + 1, requests
                fetched = b"".join(chunks[k] for _, k, _ in requests[1:])
                assert b"Profile 0" in fetched
                assert (b"Profile 1" in fetched) == (expected == 3)
                assert (b"Profile 2" in fetched) == (expected == 3)
                counts()
                ev("document.querySelector('button').click()")
                until(lambda: ev("document.querySelector('button').textContent==='1'"))
                assert counts() == [0, 0] and len(requests) == expected + 1
            assert not messages and not errors
            ev("document.querySelectorAll('button')[2].click()")
            until(lambda: ev("document.querySelector('a').pathname==='/articles/2'"))
            assert counts() == [1, 1] and not messages and len(requests) == 4
            ev("document.querySelectorAll('button')[3].click()")
            until(lambda: command("Runtime.getIsolateId") and errors)
            assert len(errors) == 1 and "Shadowed route" in errors[0] and not messages
            errors.clear()
            ev("document.querySelectorAll('button')[1].click()")
            until(lambda: ev("document.querySelector('a').pathname==='/articles/1'"))
            ev("document.querySelector('a').click()")
            until(lambda: ev("document.querySelector('p').textContent==='Article 1'"))
            assert messages == ["article guard"] and len(requests) == 5 and not errors
            print("320 factories, eager and deferred groups, direct URL, conflict and navigation passed")
        command("Profiler.stopPreciseCoverage")


def development(sdk, chrome, root):
    serve = runpy.run_path(str(HERE / "test-routing.py"))["serve"]
    for debugger in (False, True):
        app = root / ("debugger" if debugger else "hmr")
        fixture(app, 3)
        source = app / "src/shell.html"
        write(source, "<h1>First</h1>" + HTML)
        with serve(sdk, app, debugger=debugger) as url, DEV["tab"](chrome, root / (app.name + "-profile"), url) as ev:
            def wait(text):
                until(lambda: ev("document.querySelector('p')?.textContent") == text)
            wait("Child")
            if not debugger:
                ev("document.querySelector('button').click()")
                write(source, "<h1>Second</h1>" + HTML)
                until(lambda: ev("document.querySelector('h1')?.textContent") == "Second")
                assert ev("document.querySelector('button').textContent") == "1"
            ev("document.querySelector('a').click()")
            wait("Article 1")
            previous = modules(app, "debug")
            assert len(previous) == 3
            write(app / "src/article.html", "<p>Edited {{ value }}</p>")
            wait("Edited 1")
            current = modules(app, "debug")
            assert len(current) == 3 and len(current.keys() & previous.keys()) == 2
    print("Delayed import after HMR and screen replacement with both development servers passed")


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
            if (root / "grouped").is_dir():
                development(args.sdk.resolve(), args.chrome, Path(folder) / "dev")
