"""Observe anonymous reads made by a Native renderer in real request scopes."""
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from select import select
from tempfile import TemporaryDirectory
import runpy
import shutil
import socket
import ssl
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
WEB = runpy.run_path(str(HERE / "test-static-web.py"))
TLS = runpy.run_path(str(HERE / "http-tls.py"))
LOCAL = "127.0.0.1"
AUTHORITY = "browser.invalid"
FIELDS = {"Host": AUTHORITY, "Cookie": "viewer=fake-cookie", "Authorization": "Bearer fake-auth",
          "X-Forwarded-Host": "ignored.invalid", "Origin": "https://ignored.invalid",
          "X-XSRF-Token": "fake-token", "Connection": "close"}
PROBE = "/test/probe?"
DATA = "/settings/data"
LIMIT = 4194304
PUBLIC = b'{"title":"<public>"}'


def browser(port, path, method="GET"):
    conn = HTTPConnection(LOCAL, port, timeout=9)
    conn.request(method, path, headers=FIELDS)
    return conn


def result(conn):
    try:
        response = conn.getresponse()
        for name in ("Location", "Set-Cookie", "X-Upstream"):
            assert response.getheader(name) is None, name
        return response.status, response.read()
    finally:
        conn.close()


@contextmanager
def listening(binary, api, mode, env):
    port = WEB["free_port"]()
    with subprocess.Popen([binary, "--port", str(port), mode, str(api)], cwd=binary.parent,
                          env={**env, "PATH": ""}) as proc:
        try:
            for _ in range(200):
                assert proc.poll() is None, (mode, proc.returncode)
                try:
                    assert result(browser(port, "/test/health")) == (200, b"up")
                    break
                except ConnectionRefusedError:
                    time.sleep(.02)
            else:
                raise TimeoutError("Native page listener")
            yield port
        finally:
            if proc.poll() is None:
                proc.terminate()
            assert proc.wait(timeout=5) == 0


def quiet(api):
    assert not select([api], [], [], .02)[0], "unexpected additional request"


@contextmanager
def exchange(web, api, tls, target=DATA, *, page=False):
    conn = browser(web, "/test/page" if page else PROBE + target)
    try:
        with api.accept()[0] as raw:
            raw.settimeout(3)
            with tls.wrap_socket(raw, server_side=True) if tls else raw as peer:
                wire = b""
                while b"\r\n\r\n" not in wire:
                    piece = peer.recv(4096)
                    assert piece and len(wire) < 8192
                    wire += piece
                lines = wire.decode("ascii").split("\r\n")
                assert lines[0] == "GET " + target + " HTTP/1.1"
                host = "localhost" if tls else LOCAL
                assert lines[-2:] == ["", ""]
                names = []
                for line in lines[1:-2]:
                    name, value = line.split(":", 1)
                    name = name.lower()
                    assert name in ("host", "accept", "connection", "content-length"), name
                    if name == "host":
                        assert value.strip() == f"{host}:{api.getsockname()[1]}"
                    if name == "content-length":
                        assert value.strip() == "0"
                    names.append(name)
                assert names.count("host") == 1
                assert not any(x in wire for x in (b"fake-", b"browser.invalid", b"ignored.invalid"))
                yield conn, peer
    finally:
        conn.close()


def reply(peer, body=PUBLIC, *, code=200, size=None, mime="application/json", extra=b""):
    size = len(body) if size is None else size
    peer.sendall(f"HTTP/1.1 {code} Reply\r\nContent-Type: {mime}\r\nContent-Length: {size}\r\n"
                 "Connection: close\r\nSet-Cookie: test=upstream\r\nX-Upstream: no\r\n".encode()
                 + extra + b"\r\n" + body)


def success(web, api, tls, target=DATA, *, page=False, body=PUBLIC):
    with exchange(web, api, tls, target, page=page) as (conn, peer):
        reply(peer, body)
        peer.close()
        expected = b'<main>{"title":"&lt;public&gt;"}</main>' if page else body
        code, value = result(conn)
        assert (code, value) == (200, expected), (target, code, len(value), value[:80])
    quiet(api)


def released(peer, timeout):
    peer.settimeout(timeout)
    try:
        assert peer.recv(1) == b""
    except (ConnectionResetError, ssl.SSLEOFError):
        pass


def failures(web, api, tls):
    for fault in ("redirect", "size", "chunked", "disconnect", "mime", "scalar", "timeout", "cancel"):
        with exchange(web, api, tls) as (conn, peer):
            if fault == "redirect":
                reply(peer, code=307, extra=b"Location: /settings/data\r\n")
            elif fault == "size":
                reply(peer, body=b"", size=LIMIT + 1)
            elif fault == "chunked":
                peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                             b"Transfer-Encoding: chunked\r\n\r\n1\r\n[\r\n400000\r\n")
            elif fault == "disconnect":
                reply(peer, size=len(PUBLIC) + 1)
            elif fault == "mime":
                reply(peer, mime="text/plain")
            elif fault == "scalar":
                reply(peer, b'"string"')
            else:
                # A single worker must continue handling unrelated requests.
                assert result(browser(web, "/test/health")) == (200, b"up")
                if fault == "cancel":
                    conn.close()
                    released(peer, 3)
                else:
                    started = time.monotonic()
                    released(peer, 8)
                    assert 3.5 <= time.monotonic() - started < 8
            if fault not in ("timeout", "cancel"):
                peer.close()
            if fault != "cancel":
                code, error = result(conn)
                assert code == 400, (fault, code)
                expected = {"redirect": (b"status",), "size": (b"size",), "chunked": (b"size",),
                            "disconnect": (b"io", b"protocol"), "mime": (b"type",),
                            "scalar": (b"protocol",), "timeout": (b"timeout",)}
                assert error in expected[fault], (fault, error)
        quiet(api)
        success(web, api, tls)

    # Exceed the listener's request limit across successive cancellations.
    for _ in range(10):
        with exchange(web, api, tls) as (conn, peer):
            conn.close()
            released(peer, 3)
    success(web, api, tls, page=True)


def exercise(binary, work):
    env = {"SSL_CERT_FILE": str(work / "root.pem"), "SSL_CERT_DIR": str(work / "empty")}
    secure = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    secure.load_cert_chain(work / "chain.pem", work / "server.key")
    with socket.create_server((LOCAL, 0)) as api:
        api.settimeout(4)
        port = api.getsockname()[1]
        for host, value in [("--api-port", 0), ("--api-port", 65536), ("", port),
                            ("https://localhost", port), ("user@localhost", port),
                            ("localhost/path", port), ("localhost\n", port), ("localhost", 0)]:
            assert subprocess.run([binary, "--port", str(WEB["free_port"]()), host, str(value)],
                                  env={"PATH": ""}, timeout=3).returncode == 1
        with listening(binary, port, "--unconfigured", {}) as web:
            assert result(browser(web, "/test/install")) == (200, b"unchanged")
            assert result(browser(web, PROBE + DATA)) == (400, b"denied")
            quiet(api)
        for mode, tls in (("--api-port", None), ("localhost", secure)):
            with listening(binary, port, mode, env if tls else {}) as web:
                assert result(browser(web, "/test/install")) == (200, b"unchanged")
                for bad in ("", "/settings", "/settings/data/", DATA + "?token=value",
                            "//other.invalid/settings/data", "http://other.invalid/settings/data",
                            "/docs/ambiguous", "/docs/ambiguous?page=1",
                            "/docs/" + "a" * 4091, "/docs/personal", "/docs/%70ersonal", "/docs/../parts", "/docs/%2e/parts",
                            "/docs/a%2Fb/parts", "/docs/a%5Cb", "/docs/a%252Fb", "/docs/a%00",
                            "/docs/%ED%A0%80", "/docs//parts", "/docs/a/parts?tag=x&tag=y",
                            "/docs/a/parts?next=x", "/docs/%e6%97%a5", "/docs/a/parts?tag=%FF",
                            "/docs/a/parts?tag=%C0%80", "/docs/a/parts?tag=a%0A", "/docs/a/parts?tag=x&"):
                    assert result(browser(web, PROBE + bad)) == (400, b"denied"), bad
                assert result(browser(web, "/test/page", "POST"))[0] != 200
                quiet(api)
                if tls:
                    # A plain peer at the configured HTTPS port must see
                    # only a TLS handshake. Never retry as cleartext.
                    conn = browser(web, PROBE + DATA)
                    with api.accept()[0] as peer:
                        peer.settimeout(3)
                        assert peer.recv(4096).startswith(b"\x16\x03")
                        reply(peer)
                    assert result(conn) == (400, b"io")
                    quiet(api)
                success(web, api, tls, page=True)
                success(web, api, tls, "/docs/%E6%97%A5/parts?page=1&tag=a%26b")
                success(web, api, tls, "/docs/" + "a" * 4090)
                success(web, api, tls, body=b'["' + b"a" * (LIMIT - 4) + b'"]')
                failures(web, api, tls)


def standalone(sdk, work):
    # A literal Web server must not start compiling the SSR client.
    entry = WEB["ROOT"] / "examples/static-web/src/main.nx"
    packages = sdk / "packages"
    sources = subprocess.check_output([sdk / "bin/naxus-compiler", "sources", entry, packages],
                                      text=True, cwd=work, timeout=30).splitlines()
    assert str(packages / "@naxus/web/web-server.nx") in sources
    assert not any("/@naxus/public-get/" in source or "/@naxus/http-client/" in source
                   for source in sources)


def coexistence(sdk, work):
    # A screen bundle loads the delivery snapshot. The reader must use the
    # same declaration for both operations even before a page calls it.
    web = work / "web"
    src = web / "src"
    src.mkdir(parents=True)
    example = WEB["ROOT"] / "examples/static-web"
    shutil.copyfile(example / "naxus.toml", web / "naxus.toml")
    shutil.copyfile(HERE / "fixtures/public-get/public-reads.nx", src / "public-reads.nx")
    (web / "index.html").write_text("<app-root></app-root>")
    (src / "home.nx").write_text('@Component({ selector: "app-root", templateUrl: "./home.html" }) class Home {}')
    (src / "home.html").write_text("<h1>Home</h1>")
    entry = (example / "src/main.nx").read_text()
    entry = entry.replace("@WebApplication()", """import { Home } from './home.nx';
import { PublicReads } from './public-reads.nx';
@WebApplication({ root: Home })""")
    entry = entry.replace("private web: WebServer)", "private web: WebServer, private reads: PublicReads)")
    (src / "main.nx").write_text(entry)
    WEB["command"](web, sdk, "check")
    WEB["command"](web, sdk, "build", "--release")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        standalone(sdk, root)
        TLS["certificates"](root)
        (root / "empty").mkdir()
        app = root / "app"
        shutil.copytree(HERE / "fixtures/public-get", app)
        entry = app / "main.nx"
        source = entry.read_text()
        for path, name in (("public-settings", "PublicSettings"), ("public-paths", "PublicPaths"),
                           ("public-target", "PublicTarget")):
            spec = "@naxus/public-get/" + path
            entry.write_text(f"import {{ {name} }} from '{spec}';\n" + source)
            WEB["command"](app, sdk, "check", error=f"unknown export {spec} {name}")
        entry.write_text("import { nx_sys_web_store } from '@naxus/io/web-delivery-ffi';\n" + source)
        WEB["command"](app, sdk, "check", error="invalid native bindings")
        entry.write_text(source)
        WEB["command"](app, sdk, "check")
        for profile, flags in (("debug", []), ("release", ["--release"])):
            WEB["command"](app, sdk, "build", *flags)
            exercise(app / "out" / profile / "public-get", root)
            print(profile, "public GET, HTTP loopback and isolated HTTPS, limits, recovery and release passed")
        coexistence(sdk, root)
