"""Check production Native/Web products, route versions and optional live Chrome edits."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
PLAN = runpy.run_path(str(HERE / "test-js-plan.py"))
write = PLAN["write"]
WEB = (HERE.parents[1] / "examples/static-web/src/main.nx").read_text()
MANIFEST = 'name="demo"\nversion="1"\n'
ROOT = """import { Shell as Frame } from './shell.nx';
import { WebApplication as Website } from '@naxus/app';
import { WebServer } from '@naxus/web';
import { PrivateService } from './private-service.nx';
@Website({ root: Frame })
class App {
  constructor(private web: WebServer, private service: PrivateService) {}
  message(): string { return "SERVER_ENTRY" + this.service.value(); }
  run() { return this.web.listen(8080); }
}
"""
ROUTED = "import { AppRoutes } from './app-routes.nx';\n" + ROOT.replace("root: Frame", "root: Frame, routes: AppRoutes")
SHELL = """@Component({ selector: "app-root", templateUrl: "./shell.html" })
class Shell {
  count: int = 0;
  increment(): void { this.count = this.count + 1; }
}
"""
VIEW = '<main><h1>Before</h1><button (click)="increment()">{{ count }}</button></main>'
OUTLET = VIEW.replace("</main>", "<router-outlet></router-outlet></main>")
TABLE = """import { Routes } from '@naxus/router/routes';
import { Home } from './home.nx';
@Routes({ pages: [
  { path: "/", component: Home },
  { path: "/next", component: Home }
] })
class AppRoutes {}
"""
HOST = "<!doctype html><body><app-root></app-root><app-root></app-root></body>"


def run(sdk, app, *args, error=None):
    result = subprocess.run([sdk / "bin/naxus", *args], cwd=app, capture_output=True, text=True, timeout=30)
    if error is None:
        assert result.returncode == 0, result
    else:
        assert result.returncode and error in result.stdout + result.stderr, result
    return result.stdout + result.stderr


def fixture(app):
    src = app / "src"
    write(app / "naxus.toml", MANIFEST)
    write(src / "main.nx", ROOT)
    write(src / "private-service.nx", 'class PrivateService { value(): string { return "SERVER_ONLY"; } }')
    write(app / "index.html", HOST)
    write(src / "shell.nx", SHELL)
    write(src / "shell.html", VIEW)
    write(src / "app-routes.nx", TABLE)
    write(src / "home.nx", '@Component({ templateUrl: "./home.html" }) class Home {}')
    write(src / "home.html", "<p>Child</p>")
    return src


def digest(data):
    return hashlib.sha256(data).hexdigest()


def products(app, mode, expected):
    out = app / "out" / mode
    exe, js, positions = (out / name for name in ("demo", "main.mjs", "main.mjs.map"))
    record = app / ".naxus/cache/self" / ("web-" + mode)
    assert exe.is_file(), exe
    if not expected:
        for path in (js, positions, record):
            assert not path.exists() and not path.with_name("." + path.name + ".naxus-sha256").exists(), path
        return
    code = js.read_bytes()
    data = positions.read_bytes() if positions.exists() else b""
    for marker in (b"SERVER_ENTRY", b"SERVER_ONLY", b"PrivateService", b"WebServer", b"private-service.nx"):
        assert marker not in code + data, marker
    assert b'document.querySelectorAll("app-root")' in code and b"Before" not in exe.read_bytes()
    if mode == "debug":
        assert code.endswith(b"//# sourceMappingURL=main.mjs.map\n")
        source_map = json.loads(data)
        assert source_map["mappings"] and SHELL in source_map["sourcesContent"], source_map
    else:
        assert not positions.exists() and b"sourceMappingURL" not in code and b"sourcesContent" not in code
    kind, index, native, module, mapping, routes, table = record.read_text().split("\n", 6)
    assert index == "index.html " + digest((app / "index.html").read_bytes())
    assert kind == "web-v1 " + mode and native == "native " + digest(exe.read_bytes())
    assert module == "main.mjs " + digest(code)
    assert mapping == "map " + (digest(data) if data else "-")
    assert routes == "routes " + digest(table.encode()) and table.startswith("app-root\n")
    # The Native linker can be required to rerun on a non-cacheable
    # toolchain. Always compare the binary hash and all Web write times.
    stamps = [p.stat().st_mtime_ns for p in (js, positions, record) if p.exists()]
    return code, data, table, native, stamps


def compare(sdk, app, mode, flags):
    src = fixture(app)
    main = src / "main.nx"

    binary = app / "out" / mode / "demo"

    def build(expected=True, *, warm=False):
        run(sdk, app, "check")
        if warm:
            stamp = binary.stat().st_mtime_ns
            log = run(sdk, app, "build", "--explain-cache", *flags)
            assert "IR cache hit" in log, log
            if "executable cache hit" in log:
                assert binary.stat().st_mtime_ns == stamp
            else:
                assert "executable cache miss" in log, log
        else:
            run(sdk, app, "build", *flags)
        return products(app, mode, expected)

    for source in ('class App { run() { return 0.0; } }', WEB,
                   "import { ApiApplication } from '@naxus/app'; @ApiApplication() class App { run() { return 0.0; } }"):
        write(main, source)
        build(False)
    write(main, ROOT)
    first = build()
    assert build(warm=True) == first
    # Observe an actual Native-only dependency, including a literal in App.
    write(main, ROOT.replace("import { WebServer } from '@naxus/web';", "")
          .replace("private web: WebServer, ", "")
          .replace("return this.web.listen(8080);", "console.log(this.message()); return 0.0;"))
    native = build()
    assert native[:3] == first[:3]
    assert subprocess.check_output([binary], timeout=5).strip() == b"SERVER_ENTRYSERVER_ONLY"
    write(main, ROOT)
    assert build()[:3] == first[:3]
    write(src / "shell.html", OUTLET)
    write(main, ROUTED)
    added = build()
    def factory(code):
        chunk, = (binary.parent / ".naxus-web/public").glob("screen-*.mjs")
        content = chunk.read_bytes()
        assert chunk.name == "screen-" + digest(content) + ".mjs"
        assert digest(content).encode() in code
        return content

    assert b'"Child"' in factory(added[0]) and b'"Child"' not in added[0] and "/next" in added[2]
    write(src / "app-routes.nx", TABLE.replace("/next", "/second"))
    write(src / "home.html", "<p>Changed</p>")
    changed = build()
    assert changed[0] != added[0] and b'"Changed"' in factory(changed[0])
    assert b'"Child"' not in factory(changed[0]) and b"Child</p>" not in changed[0]
    assert "/second" in changed[2] and "/next" not in changed[2]
    assert build(warm=True) == changed
    run(sdk, app, "clean")
    assert build()[:3] == changed[:3]
    write(src / "shell.html", VIEW)
    write(main, ROOT)
    assert build()[:3] == first[:3]
    write(main, WEB)
    build(False)
    assert not list(app.rglob("*.mjs*"))
    write(main, ROOT)
    assert build()[:3] == first[:3]
    shutil.rmtree(app / ".naxus/cache")
    write(main, WEB)
    build(False)
    assert not list(app.rglob("*.mjs*"))
    print(mode, "CLI, static, API, root, add/change/unchanged/clean/delete and versions passed", flush=True)


def profiles(sdk, app):
    src = fixture(app)
    run(sdk, app, "build")
    debug = products(app, "debug", True)
    run(sdk, app, "build", "--release")
    release = products(app, "release", True)
    assert products(app, "debug", True) == debug
    run(sdk, app, "clean")
    run(sdk, app, "build", "--release")
    assert products(app, "release", True)[:3] == release[:3]
    out = app / "out/release"
    foreign = out / "main.mjs.map"
    foreign.write_text("foreign")
    previous = [(out / name).read_bytes() for name in ("demo", "main.mjs")]
    write(src / "shell.html", VIEW.replace("Before", "Unpublished"))
    run(sdk, app, "build", "--release", error="unmanaged output")
    assert foreign.read_text() == "foreign"
    assert previous == [(out / name).read_bytes() for name in ("demo", "main.mjs")]
    print("Debug → Release, clean rebuild and unmanaged map collision passed", flush=True)


def explicit(sdk, app):
    # Bootstrap drivers are not installed next to the selected SDK. Bind
    # both route declarations and JS runtime inputs to the supplied tree.
    src = fixture(app)
    write(src / "main.nx", ROUTED)
    write(src / "shell.html", OUTLET)
    other = app.parent / "other"
    shutil.copytree(sdk / "packages", other / "packages")
    compiler = sdk / "bin/naxus-compiler"
    ir = app / "app.ll"

    def compile_with(packages, ambient):
        return subprocess.run([compiler, "compile", src / "main.nx", packages, ir],
                              env=dict(os.environ, NAXUS_SDK=str(ambient)), cwd=app,
                              timeout=30, capture_output=True, text=True)

    result = compile_with(other / "packages", sdk)
    assert result.returncode == 1 and "invalid JS runtime dependencies links.txt" in result.stdout, result
    assert not ir.exists()
    result = compile_with(sdk / "bin/../packages", other)
    assert result.returncode == 0 and ir.stat().st_size > 0, result
    print("Explicit SDK owns both JS runtime and canonical page identities", flush=True)


def diagnostics(sdk, app):
    src = fixture(app)
    manifest = app / "naxus.toml"
    main = src / "main.nx"

    def reject(message):
        before = [p.read_bytes() for p in (manifest, main)]
        assert run(sdk, app, "check", error=message) == run(sdk, app, "build", error=message)
        assert before == [p.read_bytes() for p in (manifest, main)]
        assert not list(app.rglob("*.mjs*"))

    for target in ("native", "js"):
        write(manifest, MANIFEST + f'target="{target}"\n')
        reject("unsupported application target " + target)
    write(manifest, MANIFEST + "[web]\n")
    reject("naxus.toml")
    write(manifest, MANIFEST)
    run(sdk, app, "dev", error="unknown command dev")
    write(main, 'class App { run() { console.log("CLI"); return 0.0; } }')
    assert run(sdk, app, "debug").strip() == "CLI"
    products(app, "debug", False)
    write(main, ROOT)
    run(sdk, app, "compile", "src/main.nx", "--emit", "js", error="")
    run(sdk, app, "build", "--target", "js", error="")
    write(main, (HERE / "fixtures/nested-routing/main.nx").read_text())
    reject("NX2604 @naxus/browser does not support target native")
    write(main, ROOT)
    write(app / "index.html", '<!-- <app-root> --><script>"<app-root>"</script><p title="<app-root>">No</p>')
    reject("missing <app-root>")
    write(app / "index.html", HOST)
    write(src / "shell.nx", SHELL.replace('selector: "app-root", ', ''))
    reject("selector")
    write(src / "shell.nx", SHELL)
    write(src / "shell.nx", "import { AppRoutes } from './app-routes.nx';\n" +
          SHELL.replace("selector:", "routes: AppRoutes, selector:"))
    reject("unexpected component routes")
    write(src / "shell.nx", SHELL)
    write(main, ROUTED)
    write(src / "app-routes.nx", TABLE.replace('pages: [\n  { path: "/", component: Home },\n  { path: "/next", component: Home }\n]', 'HomeRoute: Home, notFound: Home'))
    reject("expected pages")
    write(src / "app-routes.nx", TABLE.replace("component: Home", "component: Home, lazy: 1"))
    reject("expected literal true or false for lazy")
    write(src / "app-routes.nx", TABLE)
    write(main, ROUTED.replace("root: Frame, ", "").replace("import { Shell as Frame } from './shell.nx';", ""))
    reject("routes require explicit root")
    print("retired target, dev, manual mount and invalid screen diagnostics passed", flush=True)


def pages(app):
    src = fixture(app)
    write(src / "main.nx", ROUTED)
    write(src / "shell.html", OUTLET)
    write(app / "index.html", HOST.replace("<app-root></app-root>", "", 1))
    write(src / "app-routes.nx", """import { Article } from './article.nx';
import { SlugParams } from './slug-params.nx';
""" + TABLE.replace('{ path: "/next", component: Home }',
                    '{ path: "/article/:slug", component: Article, params: SlugParams }'))
    write(src / "slug-params.nx", "struct SlugParams { slug: string; }")
    home = """import { ActivatedRoute } from '@naxus/router/activated-route';
@Component({ templateUrl: "./home.html" })
class Home {
  value: string = "";
  constructor(private route: ActivatedRoute) {}
  onInit(): void { this.value = this.route.query("tag"); }
}
"""
    article = ("import { SlugParams } from './slug-params.nx';\n" +
               home.replace("Home", "Article").replace("home.html", "article.html")
               .replace("this.route.query", 'this.route.params.slug + ":" + this.route.query'))
    write(src / "home.nx", home)
    write(src / "article.nx", article)
    for page in ("home", "article"):
        write(src / (page + ".html"), "<p>{{ value }}</p>")
    return src, home, article


def page_types(sdk, app):
    src, home, article = pages(app)
    run(sdk, app, "check")
    for path, changed, reason in [
        ("home", home.replace('query("tag")', "params.slug"), "unknown route property"),
        ("article", article.replace("params.slug", "params.title"), "unknown field"),
        ("article", article.replace(": ActivatedRoute)", ": ActivatedRoute<SlugParams>)"),
         "unexpected ActivatedRoute type argument"),
        ("app-routes", TABLE, "ActivatedRoute requires one registered page")
    ]:
        file = src / (path + ".nx")
        before = file.read_text()
        write(file, changed)
        assert run(sdk, app, "check", error=reason) == run(sdk, app, "build", error=reason)
        write(file, before)
    for mode, flags in PLAN["PROFILES"]:
        run(sdk, app, "build", *flags)
        assert "/article/:slug" in products(app, mode, True)[2]
    print("ActivatedRoute params inferred from the registered page and query-only pages passed", flush=True)


def implementations(sdk, root):
    app = root / "shop"
    src = fixture(app)
    write(root / "naxus.workspace.toml", '[packages]\nshop="shop"\nleaf="leaf"\n')
    write(app / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\nleaf="workspace:leaf"\n')
    sdk = shutil.copytree(sdk, root / "private-sdk")
    leaf = root / "leaf"
    # A single ordinary module imports a standard API. Only this private SDK
    # knows how the two implementations are laid out.
    write(leaf / "naxus.toml", 'name="leaf"\nversion="1"\n')
    write(leaf / "src/label.nx", """import { Backend } from '@naxus/platformtest/backend';
class Label {
  constructor(private backend: Backend) {}
  text(): string { return this.backend.text(); }
  unused(): string { return this.backend.unused(); }
}
""")
    impl = sdk / "packages/@naxus/platformtest"
    write(impl / "naxus.toml", 'name="platformtest"\nversion="1"\ntype="module"\n'
          '[target.native]\nsrc="server"\n[target.js]\nsrc="browser"\n')
    label = 'class Backend { text(): string { return "%s"; } unused(): string { return "PRIVATE_UNUSED"; } }'
    client = impl / "browser/backend.nx"
    write(impl / "server/backend.nx", label % "SERVER_ONLY")
    dependency = "import { Label as Display } from 'leaf/label';\n"
    write(src / "main.nx", dependency + """import { Shell } from './shell.nx';
import { WebApplication } from '@naxus/app';
@WebApplication({ root: Shell })
class App {
  constructor(private impl: Display) {}
  run() { console.log(this.impl.text()); return 0.0; }
}
""")
    write(src / "shell.nx", dependency + SHELL.replace('  count:', '''  constructor(private impl: Display) {}
  onInit(): void { console.log(this.impl.text()); }
  count:'''))
    for mode, flags in PLAN["PROFILES"]:
        out = root / ".naxus/out/shop" / mode
        module, native = out / "main.mjs", out / "shop"
        for value in ("JS_FIRST", "JS_SECOND"):
            write(client, label % value)
            run(sdk, app, "check")
            run(sdk, app, "build", *flags)
            assert subprocess.check_output([native], timeout=5) == b"SERVER_ONLY\n"
            code = module.read_bytes()
            assert value.encode() in code and b"SERVER_ONLY" not in code
            if mode == "debug":
                assert b"SERVER_ONLY" not in (out / "main.mjs.map").read_bytes()
        client.unlink()
        error = run(sdk, app, "check", error="NX2613")
        assert run(sdk, app, "build", *flags, error="NX2613") == error
        assert module.read_bytes() == code
        run(sdk, app, "clean")
        assert run(sdk, app, "build", *flags, error="NX2613") == error
        assert not module.exists()
        write(client, label % value)
        run(sdk, app, "build", *flags)
        assert module.read_bytes() == code
    print("Shared import selects Native and browser implementations, including removal and recovery", flush=True)


def public(sdk, root):
    for allowed in (False, True):
        case = root / str(allowed)
        lib, facade, app, _, _ = PLAN["web"](case, allowed)
        main = app / "src/main.nx"
        component = main.read_text().split("\n", 1)[1].replace("@WebApplication() class App",
            '@Component({ selector: "app-root", templateUrl: "./shell.html" }) class Shell')
        component = component.replace("run() {", "onInit(): void {").replace(" return 0.0;", "")
        write(app / "src/shell.nx", component)
        write(app / "src/shell.html", "<p>Screen</p>")
        write(app / "index.html", HOST)
        write(main, WEB.replace("@WebApplication()", "import { Shell } from './shell.nx';\n@WebApplication({ root: Shell })"))
        for mode, flags in PLAN["PROFILES"]:
            if allowed:
                for module in (lib, facade):
                    run(sdk, module, "build", *flags)
                run(sdk, app, "check")
                run(sdk, app, "build", *flags)
                js = case / ".naxus/out/shop" / mode / "main.mjs"
                assert b"Screen" in js.read_bytes()
            else:
                reason = "@Available: unavailable dependency Web"
                assert run(sdk, app, "check", error=reason) == run(sdk, app, "build", *flags, error=reason)
    print("Web availability, local names and public re-export selection passed", flush=True)


def calculation(sdk, comparison, root, name, executable, expected):
    source = HERE.parents[1] / "examples" / name
    app = shutil.copytree(source, root, ignore=shutil.ignore_patterns(".naxus", "out"))
    config = app / "naxus.toml"
    old = config.read_bytes()
    reason = "unsupported application target js"
    rejected = run(sdk, app, "check", error=reason)
    for profile, flags in PLAN["PROFILES"]:
        config.write_bytes(old)
        assert run(sdk, app, "build", *flags, error=reason) == rejected
        run(comparison, app, "build", *flags)
        out = app / "out" / profile
        PLAN["execute"](out / "main.mjs", expected)
        config.write_bytes(old.replace(b'target = "js"\n', b""))
        run(sdk, app, "build", *flags)
        PLAN["execute"](out / executable, expected)
        assert not (out / "main.mjs").exists()
    print(name, "private JS generator and Native execution agree", flush=True)


def shared_roots(sdk, app, chrome):
    routing = runpy.run_path(str(HERE / "test-routing.py"))
    dev = routing["DEV"]
    until = dev["until"]
    src, _, _ = pages(app)
    write(app / "index.html", HOST)
    write(src / "shared-value.nx", 'struct SharedValue { label: string = "initial"; }')
    write(src / "set-label.nx", "struct SetLabel { label: string; }")
    write(src / "shared-state.nx", """import { State } from '@naxus/store/state';
import { Action } from '@naxus/store/action';
import { Selector } from '@naxus/store/selector';
import { SharedValue } from './shared-value.nx';
import { SetLabel } from './set-label.nx';

@State(SharedValue)
class SharedState {
  @Action(SetLabel)
  setLabel(ctx: StateContext<SharedValue>, action: SetLabel): void {
    ctx.setState(patch({ label: action.label }));
  }
  @Selector()
  current(model: SharedValue): string { return model.label; }
}
""")
    write(src / "shell.nx", """import { Store } from '@naxus/store/store';
import { SharedState } from './shared-state.nx';
import { SetLabel } from './set-label.nx';
@Component({ selector: "app-root", templateUrl: "./shell.html" })
class Shell {
  count: int = 0;
  shared: string = "";
  constructor(private store: Store<SharedState>) {}
  onInit(): void { this.store.select(SharedState.current).subscribe(this, x => this.show(x)); }
  show(value: string): void { this.shared = value; }
  increment(): void {
    this.count = this.count + 1;
    this.store.dispatch(new SetLabel { label: "changed" });
  }
}
""")
    write(src / "shell.html", OUTLET.replace("<button", "<span>{{ shared }}</span><button"))
    run(sdk, app, "build")
    if not chrome:
        return
    with routing["serve"](sdk, app) as url:
        with dev["tab"](chrome, app.parent / "share-profile", url + "/?tag=home") as evaluate:
            def texts(selector):
                return evaluate(f"Array.from(document.querySelectorAll('app-root {selector}'), e => e.textContent.trim())")

            until(lambda: texts("span") == ["initial", "initial"])
            until(lambda: texts("p") == ["home", "home"])
            evaluate("document.querySelector('app-root button').click()")
            until(lambda: texts("button") == ["1", "0"])
            until(lambda: texts("span") == ["changed", "changed"])
            evaluate("history.pushState({}, '', '/article/first?tag=new'); dispatchEvent(new PopStateEvent('popstate'))")
            until(lambda: texts("p") == ["first:new", "first:new"])
            assert texts("button") == ["1", "0"] and texts("span") == ["changed", "changed"]
    print("Two mounted roots share the Store and URL while preserving local state", flush=True)


def pause_on_page(dev, app, url, events, evaluate, command):
    """Lazy factories share typed event handlers in main.mjs."""
    disk = json.loads((app / "out/debug/main.mjs.map").read_bytes())
    with urlopen(url + "/__naxus/1/main.mjs.map", timeout=5) as response:
        live = json.load(response)
    points = dev["decode"](disk["mappings"], disk["names"])
    assert points and points == dev["decode"](live["mappings"], live["names"])
    for key in ("sources", "sourcesContent"):
        assert disk[key] == live[key]
    home = disk["sources"].index("src/home.nx")
    body = (app / "src/home.nx").read_text()
    assert disk["sourcesContent"][home] == body
    line = next(i for i, text in enumerate(body.splitlines()) if "increment():" in text)
    # Select the mapped assignment, then resolve the actual V8 location.
    source = body.splitlines()[line]
    target = source.index("this.count =")
    statements = [(pos, origin) for pos, origin in points.items()
                  if origin[:2] == (home, line) and origin[2] >= target]
    assert statements, points
    (row, col), origin = max(statements)
    assert "result" in command("Debugger.enable")
    scripts = [event["params"] for event in events if event["method"] == "Debugger.scriptParsed"]
    (main,) = [script for script in scripts if script["url"].split("?")[0].endswith("/main.mjs")]
    assert any("/screen-" in script["url"] and ".mjs" in script["url"] for script in scripts)
    location = dict(scriptId=main["scriptId"], lineNumber=row, columnNumber=col)
    breakpoint = command("Debugger.setBreakpoint", location=location)["result"]
    assert breakpoint["actualLocation"]["lineNumber"] == row, (location, breakpoint)
    evaluate("setTimeout(() => document.querySelector('app-root button').click(), 0)")

    def paused():
        command("Page.getFrameTree")
        return any(event["method"] == "Debugger.paused" for event in events)

    try:
        dev["until"](paused)
        event = next(event["params"] for event in events if event["method"] == "Debugger.paused")
        assert breakpoint["breakpointId"] in event["hitBreakpoints"], event
        at = event["callFrames"][0]["location"]
        assert at == breakpoint["actualLocation"]
        mapped = max(pos for pos in points if pos[0] == at["lineNumber"] and pos[1] <= at["columnNumber"])
        assert points[mapped] == origin, (mapped, origin)
    finally:
        command("Debugger.resume")
        command("Debugger.disable")
    print("Lazy page stopped at the handler in the matching build and live source maps", flush=True)


def resume_roots(sdk, app, chrome=None):
    """Supply the paired initial HTML format independently to each registered host."""
    src = fixture(app)
    write(src / "main.nx", ROUTED)
    # The initial shell is static. The routed page owns the resumed field.
    write(src / "shell.html", "<main><h1>Before</h1><router-outlet></router-outlet></main>")
    write(src / "home.nx", SHELL.replace('selector: "app-root", ', '').replace("shell.html", "home.html").replace("class Shell", "class Home"))
    write(src / "home.html", '<p>Child</p><button (click)="increment()">{{ count }}</button>')
    write(src / "app-routes.nx", "import { RenderMode } from '@naxus/router/render-mode';\n" +
          TABLE.replace('path: "/"', 'path: "/", render: RenderMode.Server'))
    run(sdk, app, "build")
    js = (app / "out/debug/main.mjs").read_text()
    table = next(line for line in js.splitlines() if line.startswith("const nxServerRoutes="))
    (version,) = re.findall(r'\[0,"([^"]+)"\]', table)
    # Page factories can be split even for eagerly loaded routes.
    js += "".join(file.read_text() for file in (app / "out/debug/.naxus-web/public").glob("screen-*.mjs"))
    (field,) = set(re.findall(r"nxSeed\(c\.host,'(data-nx-v\d+-\d+)'", js))
    (key,) = re.findall(r"""h\.element\(c\.host,"button",'(\d+-\d+)'""", js)
    attr = f' data-nx-node="{key}"'
    if not chrome:
        assert "nxMountServerHost(host);" in js
        return
    routing = runpy.run_path(str(HERE / "test-routing.py"))
    dev = routing["DEV"]

    def markup(count, stamp):
        return (f'<app-root><template data-nx-route="0" data-nx-version="{stamp}" {field}="{count}"></template>'
                '<main data-original><h1>Before</h1><router-outlet><p data-original>Child</p>'
                f'<button{attr}><!--nx-->{count}<!--/nx--></button></router-outlet></main></app-root>')

    for index, stamps in enumerate(((version,), (version, version), ("old", version))):
        content = "".join(markup(i + 3, stamp) for i, stamp in enumerate(stamps))
        write(app / "index.html", "<!doctype html><body>" + content + "</body>")
        with routing["serve"](sdk, app) as url:
            events = []
            with dev["tab"](chrome, app.parent / f"resume-{index}", url, commands=True, on_event=events.append) as tab:
                evaluate, command = tab
                dev["until"](lambda: evaluate("!document.querySelector('app-root template') && !!document.querySelector('app-root p')"))
                expected = [stamp == version for stamp in stamps]
                for tag in ("main", "p"):
                    retained = evaluate(f"Array.from(document.querySelectorAll('app-root {tag}'), n => n.hasAttribute('data-original'))")
                    assert retained == expected, (index, tag, retained, expected, evaluate("document.body.innerHTML"))
                counts = [i + 3 if keep else 0 for i, keep in enumerate(expected)]
                values = "Array.from(document.querySelectorAll('app-root button'), n => Number(n.textContent))"
                assert evaluate(values) == counts
                if index == 0:
                    pause_on_page(dev, app, url, events, evaluate, command)
                else:
                    evaluate("document.querySelector('app-root button').click()")
                counts[0] += 1
                dev["until"](lambda: evaluate(values) == counts)
    print("Matching initial DOM retained once per root, stale sibling replaced independently", flush=True)


def live(sdk, app, chrome):
    routing = runpy.run_path(str(HERE / "test-routing.py"))
    dev = routing["DEV"]
    until = dev["until"]
    src = fixture(app)
    with routing["serve"](sdk, app) as url:
        def get(path):
            try:
                return urlopen(url + path, timeout=3).read()
            except HTTPError as error:
                assert error.code == 404, error
                return None

        with dev["tab"](chrome, app.parent / "chrome", url) as evaluate:
            until(lambda: evaluate("document.querySelectorAll('button').length === 2"))
            evaluate("document.querySelector('button').click()")
            until(lambda: evaluate("Array.from(document.querySelectorAll('button'), b => b.textContent.trim())") == ["1", "0"])
            disk = json.loads((app / "out/debug/main.mjs.map").read_bytes())
            active = json.loads(get("/__naxus/1/main.mjs.map"))
            # The live debugger also attaches local symbol names. Compare every
            # generated and original position, including source indices.
            for key in ("sources", "sourcesContent"):
                assert disk[key] == active[key], key
            points = dev["decode"](disk["mappings"], disk["names"])
            assert points and points == dev["decode"](active["mappings"], active["names"]), (disk, active)
            write(src / "shell.html", VIEW.replace("Before", "After"))
            until(lambda: evaluate("document.querySelectorAll('h1')[1]?.textContent === 'After'"))
            assert evaluate("document.querySelector('button').textContent.trim()") == "1"
            assert "HMR 2" in (app.parent / "dev.log").read_text()
            write(src / "main.nx", WEB)
            until(lambda: get("/__naxus/version") == b"3")
            assert get("/out/debug/main.mjs") is None and get("/__naxus/2/main.mjs.map") is None
            products(app, "debug", False)
    routed = app.parent / "routed"
    pages(routed)
    with routing["serve"](sdk, routed) as url:
        for i, (path, text) in enumerate([("/?tag=home", "home"), ("/article/first?tag=new", "first:new")]):
            with dev["tab"](chrome, app.parent / f"page{i}", url + path) as evaluate:
                until(lambda: evaluate("document.querySelector('app-root p')?.textContent.trim()") == text)
    print("Chrome independent roots, matching maps, HMR, deletion and page parameters passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--chrome", type=Path)
    parser.add_argument("--comparison", type=Path)
    args = parser.parse_args()
    os.environ.pop("NAXUS_SDK", None)
    sdk = args.sdk.resolve()
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        if args.chrome:
            live(sdk, root / "live", args.chrome)
            shared_roots(sdk, root / "store", args.chrome)
            resume_roots(sdk, root / "initial", args.chrome)
        else:
            if args.comparison:
                comparison = args.comparison.resolve()
                calculation(sdk, comparison, root / "greeting", "js", "hello-js", "Hello, Naxus!\n")
                calculation(sdk, comparison, root / "calculation", "js-calculation", "js-calculation", "21\n")
            subprocess.run([sys.executable, "-B", HERE / "test-initial-html.py", sdk], check=True, timeout=180)
            resume_roots(sdk, root / "initial")
            diagnostics(sdk, root / "errors")
            explicit(sdk, root / "explicit")
            for mode, flags in PLAN["PROFILES"]:
                compare(sdk, root / mode, mode, flags)
            profiles(sdk, root / "profiles")
            page_types(sdk, root / "pages")
            implementations(sdk, root / "implementations")
            public(sdk, root / "public")
            sample = shutil.copytree(HERE.parents[1] / "examples/web-screens", root / "sample",
                                     ignore=shutil.ignore_patterns("out", ".naxus"))
            run(sdk, sample, "build", "--release")
            output = sample / "out/release"
            assert (output / "web-screens").is_file() and (output / "main.mjs").is_file()
            assert not (output / "main.mjs.map").exists()
            subprocess.run(["node", HERE / "route-links.mjs", sdk], check=True, timeout=15)
            if args.comparison:
                subprocess.run([sys.executable, "-B", HERE / "test-route-links.py", sdk], check=True, timeout=240)
