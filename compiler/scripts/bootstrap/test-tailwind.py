"""M32.4.1.1, only with the approved upstream standalone CLI. No package manager or JS build tools."""
import argparse
from hashlib import sha256
from pathlib import Path
import runpy
import shutil
from tempfile import TemporaryDirectory
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
SCREENS = runpy.run_path(str(HERE / "test-web-screens.py"))
STATIC = runpy.run_path(str(HERE / "test-static-web.py"))
ROUTING = runpy.run_path(str(HERE / "test-routing.py"))
DEV = ROUTING["DEV"]
until = DEV["until"]
run = SCREENS["run"]
TOOL = ".naxus/tools/tailwindcss/4.3.5/tailwindcss-macos-arm64"
HASH = "f3f4f5d1727e2b693b8f1c9a1492b5dd87008c86ea286bee1589cb458e6235fc"
PIN = "/tools/tailwindcss 4.3.5 " + HASH + " tailwindcss-macos-arm64"
ADD = "add", "--tool", "tailwindcss"
THEME = "@theme { --color-brand: #123456; }\n"
BUTTON = '<button class="px-4 md:px-8 bg-brand focus:text-brand">Save</button>'


def cache(app, tool):
    binary = app / TOOL
    binary.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(tool, binary)
    return binary


def add(sdk, app, tool, entry="index.html", download=False):
    if not download:
        cache(app, tool)
    run(sdk, app, *ADD)
    assert sha256((app / TOOL).read_bytes()).hexdigest() == HASH
    assert (app / "naxus.lock").read_text().splitlines().count(PIN) == 1
    assert (app / "naxus.toml").read_text().count('tailwindcss = "4.3.5"') == 1
    assert (app / entry).read_text().count('href="/styles.css"') == 1
    paths = [app / name for name in ("naxus.toml", "naxus.lock", entry, "styles.css")]
    prior = [path.read_bytes() for path in paths]
    run(sdk, app, *ADD)
    assert [path.read_bytes() for path in paths] == prior
    return app / "styles.css"


def policies(sdk, work, tool):
    app = work / "ordinary"
    app.mkdir()
    (app / "main.nx").write_text("class App { run() { return 0.0; } }")
    (app / "naxus.toml").write_text(SCREENS["MANIFEST"])
    run(sdk, app, "build")
    run(sdk, app, *ADD, error="requires @WebApplication")
    assert not (app / TOOL).exists() and not (app / "styles.css").exists()
    app = work / "checked"
    SCREENS["fixture"](app)
    run(sdk, app, "build")
    assert not (app / TOOL).exists()
    run(sdk, app, "add", "--tool", "unmanaged", error="unknown build tool")
    binary = app / TOOL
    binary.parent.mkdir(parents=True)
    binary.touch()
    binary.chmod(0o700)
    binary.write_text("#!/bin/sh\ntouch ran-bad-tool\nexit 1\n")
    config = app / "naxus.toml"
    before = config.read_bytes()
    run(sdk, app, *ADD, error="invalid Tailwind CSS executable")
    assert not (app / "styles.css").exists() and config.read_bytes() == before
    if tool is None:
        config.write_bytes(before + b'[tools]\ntailwindcss="4.3.6"\n')
        run(sdk, app, "install", error="unsupported Tailwind CSS version")
        print("Opt-out and invalid target, name, executable and version checks passed without downloading", flush=True)
        return
    binary.unlink()
    css = add(sdk, app, tool)
    lock = app / "naxus.lock"
    prior = lock.read_text()
    lock.write_text(prior.replace(HASH, "0" * 64))
    run(sdk, app, "install", error="Tailwind CSS lock mismatch")
    run(sdk, app, "build", error="invalid Tailwind CSS lock")
    lock.write_text(prior)
    pinned = config.read_text()
    config.write_text(pinned.replace("4.3.5", "4.3.6"))
    run(sdk, app, "install", error="unsupported Tailwind CSS version")
    config.write_text(pinned)
    for directive in ("@config", "@plugin", "@source", "@reference", "@import"):
        css.write_text('@import "tailwindcss";\n' + directive + ' "./untrusted";\n')
        run(sdk, app, "build", error="unsupported directive")
    css.write_text('@import "tailwindcss";\n')
    (app / "public").mkdir()
    (app / "public/styles.css").write_text("keep")
    run(sdk, app, "build", error="public/styles.css conflicts")
    assert (app / "public/styles.css").read_text() == "keep"
    binary.chmod(0o700)
    binary.write_bytes(b"invalid")
    run(sdk, app, "build", error="invalid Tailwind CSS lock or executable")
    print("Non-Web refusal, opt-out, fixed version, digest, lock, directive and public asset checks passed", flush=True)


def appearance(evaluate, command):
    def measured(property_name):
        return evaluate("getComputedStyle(document.querySelector('button'))." + property_name)

    for width, padding in ((480, "16px"), (1024, "32px")):
        command("Emulation.setDeviceMetricsOverride", width=width, height=720, deviceScaleFactor=1, mobile=False)
        until(lambda: evaluate("!!document.querySelector('button')") and measured("paddingLeft") == padding)
        assert measured("backgroundColor") == "rgb(18, 52, 86)"
    evaluate("document.querySelector('button').focus()")
    until(lambda: measured("color") == "rgb(18, 52, 86)")


def static(sdk, work, tool, chrome):
    app = STATIC["site"](work / "site")
    page = app / "public/index.html"
    page.write_text(page.read_text().replace("</main>", BUTTON + "</main>"))
    (app / "styles.css").write_text(".preserved { margin: 3px; }\n")
    css = add(sdk, app, tool, "public/index.html")
    assert (app / "index.html").read_text() == "PRIVATE"
    source = css.read_text()
    assert "theme.css" in source and "utilities.css" in source and ".preserved" in source
    assert '@import "tailwindcss";' not in source and "preflight" not in source
    css.write_text(source + THEME)
    for release in (False, True):
        binary = STATIC["build"](app, sdk, release)
        with STATIC["listening"](binary, app) as port:
            status, mime, _, data = STATIC["response"](port, "/styles.css", "GET")
            assert status == 200 and mime == STATIC["CSS"], (status, mime)
            assert b".preserved" in data and b".px-4" in data and b".bg-brand" in data, data[:300]
            STATIC["pair"](port, "/styles.css", mime, data)
            STATIC["pair"](port, "/" + TOOL)
            if chrome and release:
                with DEV["tab"](chrome, work / "chrome-static", "about:blank", commands=True) as (evaluate, command):
                    command("Emulation.setScriptExecutionDisabled", value=True)
                    command("Page.navigate", url=f"http://127.0.0.1:{port}/")
                    appearance(evaluate, command)
                    assert evaluate("parseFloat(getComputedStyle(document.querySelector('h1')).marginTop) > 0")
                    assert evaluate("getComputedStyle(document.querySelector('main')).paddingLeft === '24px'")
    print("Static Web: preserved existing styles without Preflight, GET/HEAD CSS in both profiles, no JS", flush=True)


def app_sources(app):
    src = SCREENS["fixture"](app)
    (app / "index.html").write_text('<!doctype html><html><head></head><body class="mt-12"><app-root></app-root></body></html>')
    (src / "main.nx").write_text(SCREENS["ROUTED"])
    (src / "shell.html").write_text('<main><app-shared></app-shared><a [routerLink]="/next">Next</a><router-outlet></router-outlet></main>')
    (src / "shared.nx").write_text('@Component({selector:"app-shared", templateUrl:"./shared.html"}) class Shared {}')
    (src / "shared.html").write_text('<span class="font-bold">Shared</span>')
    (src / "shell.css").write_text("main { margin-top: 7px; }")
    shell = SCREENS["SHELL"].replace("templateUrl:", 'styleUrl: "./shell.css", templateUrl:')
    (src / "shell.nx").write_text("import { Shared } from './shared.nx';\n" + shell.replace("  count:", '''  color(active: boolean): string {
    if (active) { return "bg-blue-600"; }
    return "bg-red-600";
  }
  count:'''))
    (src / "home.html").write_text('<p class="border-b-8">Home</p>')
    (src / "next.nx").write_text('@Component({ templateUrl: "./next.html" }) class Next {}')
    (src / "next.html").write_text(BUTTON)
    (src / "app-routes.nx").write_text("import { Next } from './next.nx';\n" +
        SCREENS["TABLE"].replace('path: "/next", component: Home', 'path: "/next", component: Next, lazy: true'))
    return src


def screens(sdk, work, tool, chrome, download):
    app = work / "screens"
    src = app_sources(app)
    css = add(sdk, app, tool)
    assert css.read_text().strip() == '@import "tailwindcss";'
    css.write_text(css.read_text() + THEME)
    lock = (app / "naxus.lock").read_bytes()
    if download:
        (app / TOOL).unlink()
    run(sdk, app, "install")
    assert (app / "naxus.lock").read_bytes() == lock and sha256((app / TOOL).read_bytes()).hexdigest() == HASH
    run(sdk, app, "build")
    public = app / "out/debug/.naxus-web/public"
    data = (public / "styles.css").read_bytes()
    for token in (b".font-bold", b".mt-12", b".border-b-8", b".bg-blue-600", b".bg-red-600", b".px-4", b".bg-brand"):
        assert token in data, (token, data[:340])
    assert not list(public.rglob("*tailwind*")) and list(public.glob("screen-*.mjs"))
    release = app / "out/release/.naxus-web/public/styles.css"
    run(sdk, app, "build", "--release")
    assert len(release.read_bytes()) < len(data)
    (src / "home.html").write_text('<p class="pt-10">Home</p>')
    run(sdk, app, "build", "--release")
    changed = release.read_bytes()
    assert b".pt-10" in changed and b".border-b-8" not in changed
    run(sdk, app, "clean")
    run(sdk, app, "build", "--release")
    assert release.read_bytes() == changed
    print("Registered screens: fresh install, host, conditional .nx, lazy template, class removal, clean Release matched", flush=True)
    with ROUTING["serve"](sdk, app) as url:
        def read():
            with urlopen(url + "/styles.css", timeout=3) as response:
                assert response.headers.get_content_type() == "text/css"
                return response.read()
        assert b".pt-10" in read()
        (src / "home.html").write_text('<p class="pt-11">Home</p>')
        until(lambda: b".pt-11" in read() and b".pt-10" not in read(), 20)
        if chrome:
            with DEV["tab"](chrome, work / "chrome-live", url, commands=True) as (evaluate, command):
                until(lambda: evaluate("!!document.querySelector('a')"))
                evaluate("document.querySelector('a').click()")
                until(lambda: evaluate("location.pathname === '/next'"))
                appearance(evaluate, command)
                assert evaluate("getComputedStyle(document.querySelector('main')).marginTop === '7px'")
                assert evaluate("getComputedStyle(document.querySelector('app-shared span')).fontWeight === '700'")
                evaluate("window.liveButton = document.querySelector('button')")
                css.write_text(css.read_text().replace("#123456", "#654321"))
                until(lambda: evaluate("!!document.querySelector('button') && getComputedStyle(document.querySelector('button')).backgroundColor === 'rgb(101, 67, 33)'"), 20)
                assert evaluate("window.liveButton === document.querySelector('button') && window.liveButton === document.activeElement")
        else:
            css.write_text(css.read_text().replace("#123456", "#654321"))
            until(lambda: b"#654321" in read(), 20)
    print("debug: class addition/removal and theme changes reached the current stylesheet", flush=True)


def workspace(sdk, work, tool):
    repo = work / "workspace"
    app = repo / "web"
    app_sources(app)
    (repo / "naxus.workspace.toml").write_text('[packages]\ndemo="web"\nsecond="api"\n')
    api = repo / "api"
    api.mkdir()
    (api / "naxus.toml").write_text('name="second"\nversion="1"\n')
    (api / "main.nx").write_text('class App { run() { return 0.0; } }')
    cache(repo, tool)
    run(sdk, app, *ADD)
    assert not (app / "naxus.lock").exists()
    assert (repo / "naxus.lock").read_text().splitlines().count(PIN) == 1
    run(sdk, repo, "install")
    run(sdk, repo, "--package", "demo", "build")
    (repo / TOOL).unlink()
    run(sdk, repo, "--package", "second", "build")
    assert not (repo / TOOL).exists()
    print("Workspace: single tool pin and unrelated member builds offline", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("sdk", type=Path)
    parser.add_argument("tool", type=Path, nargs="?")
    parser.add_argument("--reject-only", action="store_true")
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--chrome")
    parser.add_argument("--case", choices=("static", "screens", "policies", "workspace"))
    args = parser.parse_args()
    sdk = args.sdk.resolve()
    if args.reject_only:
        assert not args.download and not args.chrome and not args.tool and not args.case
        with TemporaryDirectory() as tmp:
            policies(sdk, Path(tmp).resolve(), None)
        raise SystemExit(0)
    if not args.tool:
        parser.error("pass the approved CLI or use --reject-only")
    tool = args.tool.resolve()
    assert sha256(tool.read_bytes()).hexdigest() == HASH
    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        if args.case in (None, "policies"):
            policies(sdk, work, tool)
        if args.case in (None, "static"):
            static(sdk, work, tool, args.chrome)
        if args.case in (None, "screens"):
            screens(sdk, work, tool, args.chrome, args.download)
        if args.case in (None, "workspace"):
            workspace(sdk, work, tool)
