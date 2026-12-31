"""Build real Native listeners and inspect complete HTTP replies, including HEAD."""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import os
import runpy
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[2]
HTTP = runpy.run_path(str(Path(__file__).with_name("test-http-responses.py")))
response = HTTP["response"]
HTML = "text/html; charset=utf-8"
CSS = "text/css; charset=utf-8"
MISS = (404, "text/plain", "0", b"")
HOME_TEXT = "PRIVATE_SCREEN_HOME"


def command(app, sdk, *args, error=None):
    p = subprocess.run([sdk / "bin/naxus", *args], cwd=app, timeout=90,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert p.returncode == (1 if error else 0), (args, p)
    if error:
        assert error in p.stdout, p
    return p.stdout


def build(app, sdk, release, *, screens=False):
    command(app, sdk, "check")
    command(app, sdk, "build", *(["--release"] if release else []))
    if screens:
        product = app / "out" / ("release" if release else "debug") / "main.mjs"
        public = product.parent / ".naxus-web/public"
        entry = product.read_bytes()
        assert entry == (public / "main.mjs").read_bytes()
        # All three routes share Home. Only its referenced factory contains the template.
        screen, = public.glob("screen-*.mjs")
        content = screen.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        assert screen.name == f"screen-{digest}.mjs"
        assert f"nxLazy('{digest}'".encode() in entry
        assert f'"{HOME_TEXT}"'.encode() in content and b"PRIVATE" not in entry
        assert product.with_suffix(".mjs.map").exists() == (not release)
    else:
        assert not list(app.rglob("*.mjs")) and not list(app.rglob("*.js"))
        assert not list(app.rglob("*.mjs.map"))
    return app / "out" / ("release" if release else "debug") / "static-web"


def link_inputs(app, binary):
    ir = (app / ".naxus/cache/self/main.ll").read_text()
    assert ir.count("call i64 @nx_app_reply(") == ir.count("call i64 @nx_app_byte_length(") == 1
    assert ir.count("call double @nx_web_serve(") == 1
    assert "PRIVATE" not in ir and "call i64 @nx_app_query(" not in ir
    libraries = subprocess.check_output(["otool", "-L", binary], text=True).splitlines()[1:]
    symbols = subprocess.check_output(["nm", binary], text=True)
    for name in ("libpq", "libcrypto", "libiconv", "libsqlite", "libnode"):
        assert name not in "".join(libraries), libraries
    for symbol in ("_nxpq_", "_naxus_kv_", "_nx_sse_", "_nx_ws_", "_nx_io_open_", "_nx_desktop_"):
        assert symbol not in symbols, symbol
    assembled = (binary.parent / ".naxus-web").exists()
    assert ("_nx_sys_web_connect" in symbols) == assembled
    assert ("libz." in "".join(libraries)) == assembled
    # Debug retains unused functions from shared HTTP translation units.
    # Neither profile calls them. Release strips the unused symbols too.
    for symbol in ("nx_app_match", "naxus_http_serve", "nx_app_query"):
        assert "@" + symbol + "(" not in ir, symbol
        if binary.parent.name == "release":
            assert "_" + symbol not in symbols, symbol


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def listening(binary, cwd, default=None, *, api=None, config=None):
    port = default or free_port()
    args = [] if default else ["--port", str(port)]
    if api is not None:
        args += ["--api-port", str(api)]
    p = subprocess.Popen([binary, *args], cwd=cwd, env={"PATH": "", **(config or {})})
    try:
        for _ in range(150):
            assert p.poll() is None, p.returncode
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except ConnectionRefusedError:
                time.sleep(.02)
        else:
            raise TimeoutError("Web listener did not start")
        yield port
    finally:
        if p.poll() is None:
            p.terminate()
        assert p.wait(timeout=5) == 0, p.returncode
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0


def pair(port, url, mime=None, body=b""):
    want = (200, mime, str(len(body)), body) if mime else MISS
    for method in ("GET", "HEAD"):
        actual = response(port, url, method)
        assert actual == (want if method == "GET" else (*want[:3], b"")), (url, method, actual)


def site(folder):
    shutil.copytree(ROOT / "examples/static-web", folder, ignore=shutil.ignore_patterns("out", ".naxus"))
    for name in ("index.html", "i18n/en.json", "src/public/private.css", "secret.html"):
        path = folder / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text("PRIVATE")
    return folder


def standalone(work, sdk, release, api):
    app = site(work / "site")
    public = app / "public"
    index = (public / "index.html").read_bytes()
    css = (public / "css/site.css").read_bytes()
    (public / "empty.css").touch()
    (public / "copy.html").write_bytes(b"\xef\xbb\xbf" + index)
    (public / ".hidden.html").write_text("PRIVATE")
    for name in ("out", "__naxus", ".cache"):
        (public / name).mkdir()
        (public / name / "private.css").write_text("PRIVATE")
    (public / "private.nx").write_text("PRIVATE")
    (public / "link.html").symlink_to(app / "secret.html")
    os.link(app / "secret.html", public / "hard.html")
    (public / "alias").symlink_to(app, target_is_directory=True)
    binary = build(app, sdk, release)
    link_inputs(app, binary)
    for args in (["--port"], ["--port", "0"], ["--port", "65536"], ["--port", "1a"]):
        assert subprocess.run([binary, *args], cwd=work, timeout=3).returncode == 1
    # Run from another directory without any source files or public tree.
    exe = shutil.copy2(binary, work / "listener")
    public.rename(app / "saved")
    public.symlink_to(app / "src/public", target_is_directory=True)
    with listening(exe, work) as first:
        pair(first, "/", HTML, index)
        pair(first, "/css/site.css?v=2", CSS, css)
        pair(first, "/empty.css", CSS)
        pair(first, "/copy.html", HTML, b"\xef\xbb\xbf" + index)
        for path in ("/missing", "/missing.css", "/api", "/api/text", "/index.html", "/i18n/en.json",
                     "/src/main.nx", "/private.css", "/private.nx", "/.hidden.html", "/link.html",
                     "/out/private.css", "/__naxus/private.css", "/.cache/private.css",
                     "/hard.html", "/alias/secret.html", "/../secret.html", "/%2e%2e/secret.html",
                     "//css/site.css", "/css%2fsite.css", "/css/../index.html"):
            pair(first, path)
        assert response(first, "/", "POST") == MISS
        with listening(exe, work) as second:
            assert first != second
            pair(second, "/", HTML, index)
        pair(first, "/", HTML, index)
    pair(api, "/api/text", "text/plain", HTTP["TEXT"])
    with listening(exe, work) as web:
        assert web != api
        pair(web, "/api/text")
        pair(web, "/", HTML, index)
    pair(api, "/api/text", "text/plain", HTTP["TEXT"])
    with listening(build(app, sdk, release), work) as web:
        pair(web, "/")
        pair(web, "/private.css")
    public.unlink()
    with listening(build(app, sdk, release), work) as web:
        pair(web, "/")
    (app / "saved").rename(public)
    (public / "index.html").write_text("更新")
    (public / "added.html").write_text("new")
    (public / "css/site.css").unlink()
    with listening(build(app, sdk, release), work) as web:
        pair(web, "/", HTML, "更新".encode())
        pair(web, "/added.html", HTML, b"new")
        pair(web, "/css/site.css")


def screens(work, sdk, release, api):
    app = site(work / "screens")
    (app / "index.html").write_text("<app-root></app-root>")
    src = app / "src"
    main = src / "main.nx"
    original = main.read_text()
    main.write_text(original.replace("@WebApplication()", """import { Shell } from './shell.nx';
import { AppRoutes } from './app-routes.nx';
@WebApplication({ root: Shell, routes: AppRoutes })"""))
    for name in ("shell", "home"):
        shutil.copy2(ROOT / f"scripts/bootstrap/fixtures/nested-routing/{name}.nx", src)
    (src / "shell.html").write_text("<main><router-outlet></router-outlet></main>")
    (src / "home.html").write_text(f"<h1>{HOME_TEXT}</h1>")
    table = src / "app-routes.nx"
    table.write_text("""import { Routes } from '@naxus/router/routes';
import { Home } from './home.nx';
import { Params } from './params.nx';
@Routes({ pages: [
  { path: "/", component: Home },
  { path: "/guide", component: Home },
  { path: "/article", children: [
    { path: ":id", params: Params, component: Home }
  ] }
] })
class AppRoutes {}
""")
    params = src / "params.nx"
    params.write_text("struct Params { id: int; }")
    public = app / "public"

    def conflict(file, route, location=table):
        reports = []
        for args in (["check"], ["build", *(["--release"] if release else [])]):
            output = command(app, sdk, *args, error=f"public file {file} conflicts with route {route}")
            lines = output.splitlines()
            assert str(location) in lines, output
            i = lines.index(str(location))
            row, col = map(int, lines[i + 1:i + 3])
            assert row > 0 and col > 0, output
            reports.append(lines[i:i + 4])
        assert reports[0] == reports[1], reports

    conflict(public / "index.html", "/")
    (public / "index.html").unlink()
    guide = public / "guide"
    guide.write_text("fixed")
    conflict(guide, "/guide")
    guide.unlink()
    (public / "article").mkdir()
    numeric = public / "article/7"
    numeric.write_text("example")
    conflict(numeric, "/article/:id")
    word = numeric.rename(public / "article/help")
    css = (public / "css/site.css").read_bytes()
    png = bytes.fromhex("89504e470d0a1a0a") + bytes(range(256))
    (public / "sample.png").write_bytes(png)
    (public / "favicon.ico").write_bytes(b"\0\0\1\0\xff")
    (public / "unlisted.js").write_text("PRIVATE")
    binary = build(app, sdk, release, screens=True)
    link_inputs(app, binary)
    screen, = (binary.parent / ".naxus-web/public").glob("screen-*.mjs")
    with listening(binary, work) as web:
        pair(web, "/css/site.css", CSS, css)
        pair(web, "/")
        pair(web, "/article/7")
        pair(web, "/main.mjs")
        pair(web, "/" + screen.name)
    # Run the assembled set separately. The loose executable above must
    # still have exactly its original, embedded HTML/CSS behavior.
    delivery = runpy.run_path(str(Path(__file__).with_name("web-delivery.py")))
    delivery["exercise"](work, binary.parent / ".naxus-web", api, png, css, pair, listening)
    params.write_text("struct Params { id: string; }")
    conflict(word, "/article/:id")
    public.rename(app / "saved")
    # A more specific non-client page takes precedence over a string
    # parameter. Serving its actual initial document belongs to rendering.
    source = table.read_text()
    table.write_text("import { RenderMode } from '@naxus/router/render-mode';\n" +
                     source.replace('    { path: ":id",',
                                    '    { path: "latest", component: Home, render: RenderMode.Server },\n'
                                    '    { path: ":id",'))
    loose = build(app, sdk, release, screens=True)
    with listening(loose, work) as web:
        pair(web, "/")
        pair(web, "/css/site.css")
    bundle = loose.parent / ".naxus-web"
    with listening(bundle / "native", work) as web:
        pair(web, "/article/name", HTML, (bundle / "index.html").read_bytes())
        pair(web, "/article/latest")
        pair(web, "/css/site.css")
    table.write_text(source)

    main.write_text(original.replace("@WebApplication()", """import { Home } from './home.nx';
@WebApplication({ root: Home })"""))
    home = src / "home.nx"
    home.write_text(home.read_text().replace("templateUrl:", 'selector: "app-root", templateUrl:'))
    command(app, sdk, "check")
    public.mkdir()
    (public / "index.html").write_text("duplicate")
    conflict(public / "index.html", "/", main)


def startup(work, sdk, release):
    app = site(work / "startup")
    main = app / "src/main.nx"
    original = main.read_text()
    main.write_text(original.replace("@WebApplication()", ""))
    command(app, sdk, "check", error="unavailable dependency Cli -> @naxus/web/WebServer")
    main.write_text(original.replace("WebApplication", "ApiApplication"))
    command(app, sdk, "check", error="unavailable dependency Api -> @naxus/web/WebServer")
    for bad in (0, 65536):
        main.write_text(original.replace("8080", str(bad)))
        command(app, sdk, "check", error="invalid Web listen port")
    port = free_port()
    aliased = original.replace("WebServer }", "WebServer as Site }").replace("web: WebServer", "web: Site")
    main.write_text(aliased.replace("8080", str(port)))
    with listening(build(app, sdk, release), work, default=port) as web:
        pair(web, "/", HTML, (app / "public/index.html").read_bytes())


if __name__ == "__main__":
    sdk = Path(sys.argv[1]).resolve()
    for release in (False, True):
        with TemporaryDirectory() as temp:
            work = Path(temp).resolve()
            with HTTP["server"](work / "api", sdk, release, True) as api:
                standalone(work, sdk, release, api)
                screens(work, sdk, release, api)
            startup(work, sdk, release)
            print("Release" if release else "Debug", "static Web, request bytes, restart, API, links and routes passed")
