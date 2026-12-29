"""Compare actual response bytes across both Native listeners, using a private SDK."""
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).with_name("fixtures") / "http-response"
PLAIN = "text/plain"
JSON = "application/json"
# The existing query, parameter and miss cases. Include both a handler 404
# and a route miss, which have different bodies.
ROUTES = [
    ("/api/echo?a=b", 200, PLAIN, b"a=b"),
    ("/api/echo-q?q=hello", 200, PLAIN, b"hello"),
    ("/api/echo-q", 400, PLAIN, b"missing q"),
    ("/api/users/42", 200, JSON, b"user=42"),
    ("/api/users/7", 404, PLAIN, b"not found"),
    ("/api/tags/red", 200, PLAIN, b"red"),
    ("/unknown", 404, PLAIN, b""),
    ("/api/users/x", 404, PLAIN, b""),
]
TEXT = "日本語".encode()
CASES = ROUTES + [
    ("/api/tags/fixed", 200, PLAIN, b"fixed"),
    ("/api/text", 200, PLAIN, TEXT),
    ("/api/empty", 200, None, b""),
    ("/api/zero", 200, PLAIN, b""),
    ("/api/bad", 400, PLAIN, "入力".encode()),
    ("/api/custom?q=raw", 201, "text/example", b"q=raw"),
    ("/api/json", 200, JSON, b'{"label":"blue"}'),
    ("/api/fail", 500, PLAIN, b""),
    ("/api/fail?again", 200, PLAIN, b"retry"),
    ("/api/selected", 200, PLAIN, b"first"),
]
CUSTOM = [("/summary", 200, PLAIN, b"summary"), ("/list", 200, PLAIN, b"reports"),
          ("/export", 200, PLAIN, b"reports"), ("/other", 410, PLAIN, b"report retired"),
          ("/manual", 404, PLAIN, b"Not Found")]


def response(port, path, method="GET", data=b""):
    """Read until close, including any unexpected bytes after a HEAD or 204."""
    with socket.create_connection(("127.0.0.1", port), timeout=4) as sock:
        sock.sendall((f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
                      f"Connection: close\r\nContent-Length: {len(data)}\r\n\r\n").encode() + data)
        with sock.makefile("rb") as stream:
            raw = stream.read()
            if not raw:
                raise EOFError("no response")
            header, body = raw.split(b"\r\n\r\n", 1)
    first, *lines = header.decode("latin1").split("\r\n")
    fields = {}
    for line in lines:
        key, value = line.split(":", 1)
        fields.setdefault(key.lower(), []).append(value.strip())
    def unique(name):
        values = fields.get(name, [])
        assert len(values) <= 1, (path, name, values)
        return values[0] if values else None
    return int(first.split()[1]), unique("content-type"), unique("content-length"), body


def check(port, cases):
    results = []
    for path, status, mime, body in cases:
        actual = response(port, path)
        assert actual == (status, mime, str(len(body)), body), (path, actual)
        results.append(actual)
    return results


def disconnect(port):
    # Drop the connection during a handler, then ensure a fresh request
    # does not inherit state. Subscription cancellation is tested separately.
    for _ in range(3):
        with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
            sock.sendall(b"GET /api/text HTTP/1.1\r\nHost: localhost\r\n\r\n")
            time.sleep(.003)
    time.sleep(.04)
    check(port, [("/api/text", 200, PLAIN, TEXT)])


def fixture(root, web, custom):
    if custom:
        shutil.copytree(ROOT / "examples/routing", root)
        # The old sample imports internal files. Use the module entry point.
        for file in root.glob("*.nx"):
            file.write_text(re.sub(r"from '@naxus/http/[a-z-]+'", "from '@naxus/http'", file.read_text()))
        ctl = root / "report-controller.nx"
        if web:
            # ApiApplication discovers directly imported controllers.
            ctl.write_text(ctl.read_text().replace("import { Get }", "import { Controller, Get }")
                           .replace("@UseRouter(ReportRouter)", '@Controller("")\n@UseRouter(ReportRouter)'))
        # An earlier custom alias competes with a later literal candidate.
        ctl.write_text(ctl.read_text().rstrip()[:-1] +
                       '  @Get("/export")\n  literal() { return Http.ok("literal"); }\n}\n')
        router = root / "report-router.nx"
        router.write_text(router.read_text().replace('    return new HttpResponse',
            '    if (req.path == "/manual") { return this.standard.fallback(req); }\n    return new HttpResponse'))
        main = (root / "main.nx").read_text().replace("19083", "19080")
        if web:
            main = (FIXTURE / "web.nx").read_text().replace("UserController", "ReportController")
            main = main.replace("user-controller", "report-controller")
            main = main.replace("import { ReplyController } from './reply-controller.nx';\n", "")
        (root / "main.nx").write_text(main)
        return
    shutil.copytree(FIXTURE, root)
    for name in ("user-controller", "create-user", "user-service"):
        shutil.copy(ROOT / f"examples/http/{name}.nx", root)
    if web:
        shutil.copy(root / "web.nx", root / "main.nx")
        ctl = root / "reply-controller.nx"
        # Exercise resumption, not just synchronous methods on HttpServer.
        data, count = re.subn(r"^  (\w+\([^)]*\)) \{$", r"  async \1 {\n    await Task.sleep(15);",
                              ctl.read_text(), flags=re.M)
        assert count == 13, count
        ctl.write_text(data)


@contextmanager
def server(root, sdk, release, web, custom=False):
    source = root / "src"
    fixture(source, web, custom)
    with socket.socket() as bound:
        bound.bind(("127.0.0.1", 0))
        port = bound.getsockname()[1]
        main = source / "main.nx"
        main.write_text(main.read_text().replace("19080", str(port)))
        dest = root / "out"
        command = [sdk / "bin/naxus-compiler", "build", main, sdk, dest]
        subprocess.run(command + (["--release"] if release else []), cwd=root, check=True, timeout=90)
        ir = (dest / "main.ll").read_text()
        assert ir.count("call i64 @nx_app_reply(") == 1
        assert ir.count("call i64 @nx_app_byte_length(") == 1
        assert ir.index("respond:") < ir.index("call i64 @nx_app_byte_length(") < ir.index("call i64 @nx_app_reply(")
        assert "call i64 @nx_app_match(" in ir
        if custom:
            assert "@nx_app_query(" not in ir and "@nx_app_parameter(" not in ir
        elif web:
            assert "call i64 @nx_app_wait(" in ir
    proc = subprocess.Popen([dest / "naxus"], cwd=root)
    try:
        for _ in range(150):
            assert proc.poll() is None, proc.returncode
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except ConnectionRefusedError:
                time.sleep(.02)
        else:
            raise TimeoutError("listener did not start")
        yield port
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=5)


@contextmanager
def router_exports(sdk):
    # M32.1.2 does not export these two names. Exercise the actual package
    # implementation in a disposable SDK without changing the public API.
    module = sdk / "packages/@naxus/http/main.nx"
    original = module.read_text()
    imports = ("import { HttpRouter } from './http-router.nx';\n"
               "import { UseRouter } from './use-router.nx';\n")
    assert original.count("exports: [") == 1
    try:
        module.write_text(imports + original.replace("exports: [", "exports: [HttpRouter, UseRouter, "))
        yield
    finally:
        module.write_text(original)


def verify(work, sdk, release, custom):
    results = []
    for web in (False, True):
        root = work / f"{release}-{custom}-{web}"
        with server(root, sdk, release, web, custom) as port:
            results.append(check(port, CUSTOM if custom else CASES))
            if not custom:
                data = TEXT + b"\x00tail"
                assert response(port, "/api/bytes", "POST", data) == (200, PLAIN, str(len(data)), data)
                if web:
                    assert response(port, "/api/text", "HEAD") == (200, PLAIN, str(len(TEXT)), b"")
                    assert response(port, "/api/no-content") == (204, None, None, b"")
                    assert response(port, "/api/cached") == (304, PLAIN, None, b"")
                else:
                    # The legacy synchronous listener sends the usual fields for these.
                    assert response(port, "/api/no-content") == (204, PLAIN, "0", b"")
                    assert response(port, "/api/cached") == (304, PLAIN, "0", b"")
                disconnect(port)
    assert results[0] == results[1]
    print("release" if release else "debug", len(results[0]), "paired responses OK",
          "(custom, test-only router exports)" if custom else "(public exports, bytes, framing, disconnect and retry)")


def boundaries():
    # Only inspect handler response paths. Request parsing, admission and
    # three-slot callbacks from the old Rust compiler have no HttpWire.
    def inspect(source):
        assert not re.search(r'\b(?:200|204|302|304|400|404|500)\b|text/plain|application/json|Not Found', source)
    files = [ROOT / "src/codegen/llvm/application-emitter.nx",
             *sorted((ROOT / "src/semantic/application").glob("*.nx"))]
    for file in files:
        inspect(file.read_text())
    runtime = ROOT / "runtime"
    for name in ("application", "service_http", "service_web"):
        code = (runtime / f"naxus_{name}.c").read_text()
        if name == "service_web":
            code = code.split("Word nx_app_is_json(")[0]  # request Content-Type
        inspect(code)
    sync = (runtime / "naxus_http.c").read_text()
    inspect(sync[sync.index("static void send_response("):sync.index("static void reject_request(")])
    inspect(sync[sync.index("NaxusHttpResponse response ="):])
    web = (runtime / "naxus_web.c").read_text()
    inspect(web[web.index("static int reply("):web.index("static void handle_request(")])
    inspect((runtime / "naxus_http_reply.h").read_text().split("static inline NxHttpResponse nx_http_unframed")[0])
    print("no handler policy literals in lowering, generation, dispatch or prepared writes")


def reject_invalid(work, sdk):
    src = work / "invalid"
    fixture(src, False, False)
    ctl = src / "reply-controller.nx"
    good = ctl.read_text()
    wire = sdk / "packages/@naxus/http/http-wire.nx"
    layout = wire.read_text()
    def reject():
        output = work / "bad.ll"
        p = subprocess.run([sdk / "bin/naxus-compiler", "compile", src / "main.nx",
                            sdk / "packages", output], capture_output=True, timeout=15)
        assert p.returncode == 1 and not output.exists(), p
    for before, after in [('Http.ok("fixed")', 'Http.ok(1)'), ('Http.empty()', 'Http.empty("x")'),
                          ('Http.badRequest("入力")', 'Http.badRequest()')]:
        assert before in good
        ctl.write_text(good.replace(before, after))
        reject()
    ctl.write_text(good)
    wire.write_text(layout.replace("  reason: string;\n  contentType: string;",
                                   "  contentType: string;\n  reason: string;"))
    assert wire.read_text() != layout
    reject()
    wire.write_text(layout)
    rules = sdk / "packages/@naxus/http/http-response-rules.nx"
    source = rules.read_text()
    assert source.count("body.byteLength()") == 1
    rules.write_text(source.replace("body.byteLength()", "body.byteLength(1)"))
    reject()
    rules.write_text(source)
    print("invalid HTTP and byteLength arguments and reordered HttpWire rejected before generation")


def mutate(work, sdk):
    rules = sdk / "packages/@naxus/http/http-response-rules.nx"
    source = rules.read_text()
    for before, after in [
        ('status: 200.0, body: body, contentType: ""', 'status: 202.0, body: body, contentType: ""'),
        ('status: 404.0, body: ""', 'status: 410.0, body: "gone"'),
        ('status: 500.0, body: ""', 'status: 503.0, body: "retry"'),
        ('"text/plain"', '"text/probe"'), ('"application/json"', '"application/probe"'),
        ('status: 400.0', 'status: 422.0'),
    ]:
        assert source.count(before) == 1
        source = source.replace(before, after)
    rules.write_text(source)
    for web in (False, True):
        with server(work / f"mutant-{web}", sdk, False, web) as port:
            check(port, [("/api/text", 202, "text/probe", TEXT),
                         ("/api/json", 200, "application/probe", b'{"label":"blue"}'),
                         ("/api/bad", 422, "text/probe", "入力".encode()),
                         ("/unknown", 410, "text/probe", b"gone"),
                         ("/api/fail", 503, "text/probe", b"retry"),
                         ("/api/custom?q=raw", 201, "text/example", b"q=raw")])
    print("package-only changes reached both listeners")
    # A stale or forged byte count must not reach either socket.
    assert source.count("length: body.byteLength()") == 1
    rules.write_text(source.replace("length: body.byteLength()", "length: mime.byteLength()"))
    for web in (False, True):
        with server(work / f"bad-length-{web}", sdk, False, web) as port:
            # An invalid failure frame is not a reason to retry indefinitely.
            try:
                response(port, "/api/text")
            except EOFError:
                pass
            else:
                raise AssertionError("unexpected response with inconsistent byte length")
    print("invalid response and recovery lengths closed both connections")


if __name__ == "__main__":
    boundaries()
    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        sdk = work / "sdk"
        for folder in ("bin", "runtime", "packages", "lib"):
            shutil.copytree(Path(sys.argv[1]).resolve() / folder, sdk / folder)
        http = sdk / "runtime/naxus_http.c"
        assert "htonl(INADDR_ANY)" in http.read_text()
        http.write_text(http.read_text().replace("htonl(INADDR_ANY)", "htonl(INADDR_LOOPBACK)"))
        for release in (False, True):
            verify(work, sdk, release, False)
        with router_exports(sdk):
            for release in (False, True):
                verify(work, sdk, release, True)
        reject_invalid(work, sdk)
        mutate(work, sdk)
