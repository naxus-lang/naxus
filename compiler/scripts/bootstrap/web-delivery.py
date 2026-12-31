"""Exercise the SDK's assembled listener with real Native API responses."""
import gzip
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import shutil
import socket
import subprocess


def request(port, url, encoding, method="GET"):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, url, headers={"Accept-Encoding": encoding})
        response = connection.getresponse()
        body = response.read()
        assert response.status == 200, (url, response.status, body[:80])
        assert not response.getheader("Transfer-Encoding")
        return dict((k.lower(), v) for k, v in response.getheaders()), body
    finally:
        connection.close()


def representations(port, url, expected, compress):
    for encoding, accepted in [
            ("identity", False), ("br, GZip; q=0.5", True),
            ("gzip;q=0, *;q=1", False), ("notgzip", False), ("*", True)]:
        fields, body = request(port, url, encoding)
        assert fields["cache-control"] == "no-store"
        assert fields["referrer-policy"] == "no-referrer"
        assert fields["x-content-type-options"] == "nosniff"
        if url == "/":
            assert fields["x-robots-tag"] == "noindex, nofollow"
            csp = fields["content-security-policy"].split("; ")
            assert {"script-src 'self'", "object-src 'none'", "base-uri 'none'", "connect-src 'self'"} <= set(csp)
        assert fields.get("vary") == ("Accept-Encoding" if compress else None)
        encoded = accepted and compress
        assert fields.get("content-encoding") == ("gzip" if encoded else None)
        assert int(fields["content-length"]) == len(body)
        assert (gzip.decompress(body) if encoded else body) == expected
        assert request(port, url, encoding, "HEAD") == (fields, b"")


def raw(port, path, method="GET", data=b"", headers=b""):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall((f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
                   f"Connection: close\r\nContent-Length: {len(data)}\r\n").encode()
                  + headers + b"\r\n" + data)
        with s.makefile("rb") as f:
            return f.read()


def check_api(api, web):
    for url in ("echo?q=%E6%97%A5+%26&x=1&x=2", "zero", "custom?x=1", "empty",
                "text", "bad", "json", "no-content", "cached", "fail", "missing"):
        path = "/api/" + url
        direct = raw(api, path)
        assert direct.startswith(b"HTTP/1.1 ") and raw(web, path) == direct, (url, direct[:200])
    assert raw(web, "/api/text", "HEAD") == raw(api, "/api/text", "HEAD")
    for data in (b"\0hello\xff", bytes(range(256)) * 1024, "本文".encode()):
        direct = raw(api, "/api/bytes", "POST", data)
        assert direct.partition(b"\r\n\r\n")[2] == data
        assert raw(web, "/api/bytes", "POST", data) == direct
    # Alternate upstream, compressed static and missing replies on the
    # same client connection. No bytes or fields can cross requests.
    connection = HTTPConnection("127.0.0.1", web, timeout=5)
    try:
        for uri, status in (("/api/text", 200), ("/guide", 200), ("/api/no-content", 204),
                            ("/api/missing", 404), ("/api/text", 200)):
            connection.request("GET", uri, headers={"Accept-Encoding": "gzip"})
            reply = connection.getresponse()
            body = reply.read()
            assert reply.status == status and not reply.will_close, (uri, reply.status)
            if uri == "/guide":
                assert reply.getheader("Content-Encoding") == "gzip"
                assert b"/main.mjs" in gzip.decompress(body)
            else:
                assert not reply.getheader("Content-Encoding")
                assert not reply.getheader("Content-Security-Policy")
                assert body == ("日本語".encode() if uri == "/api/text" else b"")
    finally:
        connection.close()
    for fields in (b"Content-Type: a\r\nContent-Type: b\r\n", b"Expect: unsupported\r\n"):
        direct = raw(api, "/api/text", headers=fields)
        assert direct.startswith(b"HTTP/1.1 4")
        assert raw(web, "/api/text", headers=fields) == direct


def authorization(binary, work, listening):
    endpoint = "https://identity.example.invalid/authorize"
    path = "/api/login"
    config = {"NAXUS_WEB_AUTH_PATH": path, "NAXUS_WEB_AUTH_ENDPOINT": endpoint}

    class Provider(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Content-Length", "0")
            self.send_header("Set-Cookie", "flow=fixture")
            self.send_header("Location", self.server.destination)
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Provider) as api:
        worker = Thread(target=api.serve_forever, args=(.05,))
        worker.start()
        try:
            api.destination = endpoint + "?prompt=select_account"
            with listening(binary, work, api=api.server_port) as web:
                assert raw(web, path).startswith(b"HTTP/1.1 502")
            with listening(binary, work, api=api.server_port, config=config) as web:
                ok = raw(web, path)
                assert ok.startswith(b"HTTP/1.1 302") and api.destination.encode() in ok
                assert b"Set-Cookie: flow=fixture" in ok
                for route, destination in (("/api/other", api.destination), (path, endpoint + "/other?x=1")):
                    api.destination = destination
                    reply = raw(web, route)
                    assert reply.startswith(b"HTTP/1.1 502")
                    assert b"Location:" not in reply and b"Set-Cookie:" not in reply
                api.destination = "/welcome"
                assert b"Location: /welcome" in raw(web, path)
        finally:
            api.shutdown()
            worker.join()


def exercise(work, bundle, api, png, css, pair, listening):
    public = bundle / "public"
    binary = bundle / "native"
    html = (bundle / "index.html").read_bytes()
    script = (public / "main.mjs").read_bytes()
    with listening(binary, work) as web:
        for url in ("/", "/guide?x=1", "/article/7", "/article/-2147483648",
                    "/article/2147483647/", "/article/0007"):
            pair(web, url, "text/html; charset=utf-8", html)
        for url in ("/api", "/api/text", "/guide.html", "/article/2147483648",
                    "/article/-2147483649", "/article/word", "/article/7.png",
                    "/article//7", "/article/+7", "/article/7//", "/unlisted.js",
                    "/main.mjs.map", "/index.html", "/dto", "/web-v1", "/native", "/.version"):
            pair(web, url)
        pair(web, "/sample.png", "image/png", png)
        pair(web, "/favicon.ico", "image/x-icon", b"\0\0\1\0\xff")
        pair(web, "/css/site.css", "text/css; charset=utf-8", css)
        for path in public.glob("*.mjs"):
            pair(web, "/" + path.name, "text/javascript; charset=utf-8", path.read_bytes())
        representations(web, "/", html, True)
        representations(web, "/main.mjs", script, True)
        representations(web, "/sample.png", png, False)
    with listening(binary, work, api=api) as web:
        check_api(api, web)
        assert raw(web, "/apiary/text").startswith(b"HTTP/1.1 404")
    authorization(binary, work, listening)
    # A running process retains its original pinned files. Reopening a
    # missing, mixed or expanded set must fail before binding the socket.
    copy = work / "isolated/.naxus-web"
    shutil.copytree(bundle, copy)
    exe = copy / "native"

    def rejected(*args):
        result = subprocess.run([exe, *args], env={"PATH": ""}, cwd=work, timeout=4,
                                capture_output=True)
        assert result.returncode == 1, (args, result)

    rejected("--port", "1234", "--api-port", "1234")
    rejected("--api-port", "0")
    rejected("--api-port", "1234", "--api-port", "1235")
    rejected("--api-port", "1234x")
    with listening(exe, work) as web:
        new = copy / "public/missing.png"
        new.write_bytes(png)
        pair(web, "/missing.png")
        rejected()
        new.unlink()
        for name in ("public/main.mjs", "web-v1", "dto", ".version", "index.html"):
            current = copy / name
            original = current.read_bytes()
            current.unlink()
            rejected()
            current.write_bytes(original)
            if name != "public/main.mjs":
                current.write_bytes(original + b"\n")
                rejected()
                current.write_bytes(original)
        pair(web, "/main.mjs", "text/javascript; charset=utf-8", script)
    with listening(exe, work) as web:
        pair(web, "/", "text/html; charset=utf-8", html)
