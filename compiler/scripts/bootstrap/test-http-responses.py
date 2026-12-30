"""Compare actual response bytes across both Native listeners, using a private SDK."""
from contextlib import contextmanager
from pathlib import Path
import re
import runpy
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
    ("/api/users/+42", 200, JSON, b"user=42"),
    ("/api/users/-1", 404, PLAIN, b""),
    ("/api/users/42/1", 404, PLAIN, b""),
    ("/api/tags/a%2Fb+z", 200, PLAIN, b"a%2Fb+z"),
    ("/api/tags/", 404, PLAIN, b""),
    ("/api/tags/a/b", 404, PLAIN, b""),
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
        ctl = root / "report-controller.nx"
        if web:
            # ApiApplication discovers directly imported controllers.
            ctl.write_text(ctl.read_text().replace("import { Get,", "import { Controller, Get,")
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
        assert count == 15, count
        ctl.write_text(data)


def mixed(source, web):
    # Place a default controller on each side of a custom fallback.
    entry = source / "main.nx"
    for which in ("Before", "After"):
        extra = ""
        if which == "Before":
            extra = '  @Get("/earlier/:id")\n  dynamic(id: string) { return Http.ok(id); }\n'
        (source / f"{which.lower()}-controller.nx").write_text(
            "import { Controller, Get } from '@naxus/http';\n"
            f'@Controller("")\nclass {which}Controller {{\n'
            f'  @Get("/{which.lower()}")\n  fixed() {{ return Http.ok("{which}"); }}\n' + extra + '}\n')
    imports = "".join(f"import {{ {name}Controller }} from './{name.lower()}-controller.nx';\n"
                      for name in ("Before", "Report", "After"))
    if web:
        entry.write_text(imports + "\n".join(line for line in entry.read_text().splitlines() if "Controller" not in line))
    else:
        (source / "gateway.nx").write_text("import { HttpCompose } from '@naxus/http';\n" + imports +
            "@HttpCompose()\nclass Gateway {\n"
            "  constructor(private a: BeforeController, private b: ReportController, private c: AfterController) {}\n}\n")
        shutil.copy(FIXTURE / "main.nx", entry)


@contextmanager
def server(root, sdk, release, web, custom=False, delegated=False):
    source = root / "src"
    fixture(source, web, custom)
    if delegated:
        mixed(source, web)
        # Forwarding a mutable selector cannot be folded as a literal.
        router = source / "report-router.nx"
        original = router.read_text()
        call = "return this.standard.matches(req, method, path, parameter);"
        assert original.count(call) == 1
        router.write_text(original.replace(call, """
    let selector = parameter;
    if (req.path == "/items/special") { selector = "string"; }
    return this.standard.matches(req, method, path, selector);"""))
        ctl = source / "report-controller.nx"
        ctl.write_text(ctl.read_text().rstrip()[:-1] +
                       '  @Get("/items/:id")\n  item(id: int) { if (id == 42) { return Http.ok("item"); } return Http.badRequest("other"); }\n}\n')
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
        assert ir[ir.index("respond:"):].count("call i64 @nx_app_byte_length(") == 1
        assert ir.index("respond:") < ir.index("call i64 @nx_app_byte_length(", ir.index("respond:")) < ir.index("call i64 @nx_app_reply(")
        assert "@nx_app_match(" not in ir and "call i64 @nx_app_equal(" in ir
        if not custom:
            assert all("call i64 @nx_app_" + op + "(" in ir for op in
                       ("last", "range_equal", "find", "parameter_int", "parameter_text"))
        assert "@nx_app_segment_" not in ir
        assert "_naxus_http_route_param_" not in subprocess.check_output(["nm", dest / "naxus"], text=True)
        if delegated:
            assert "call i64 @nx_app_parameter_int(" in ir
        elif custom:
            assert "@nx_app_query(" not in ir and "@nx_app_parameter_" not in ir
            assert "@nx_app_last(" not in ir and "@nx_app_capture(" not in ir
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
def check_copies(sdk):
    # In the instrumented SDK the listener's request buffers must survive
    # dispatch, while HEAD has only its length. Inspect the published frame.
    service = sdk / "runtime/naxus_service_http.c"
    source = service.read_text()
    anchor = "    out->frame.state = NX_HTTP_PREPARED;"
    assert source.count(anchor) == 1
    probe = """
    if (!store || (store->head && data)) abort();
    if (!store->head && req && body->len &&
        (body == req->body || body == req->query || body == &store->body))
        if (data != &store->body || data->data != body->data) abort();
    if (type->len && type->len <= sizeof store->media && mime != &store->type) abort();
"""
    try:
        service.write_text(source.replace(anchor, probe + anchor))
        yield
    finally:
        service.write_text(source)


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
                    assert response(port, "/api/discard") == (204, None, None, b"")
                    assert response(port, "/api/modified") == (304, "text/example", None, b"")
                    assert response(port, "/api/tags/" + "a" * 512) == (200, PLAIN, "511", b"a" * 511)
                else:
                    # The legacy synchronous listener sends the usual fields for these.
                    assert response(port, "/api/no-content") == (204, PLAIN, "0", b"")
                    assert response(port, "/api/cached") == (304, PLAIN, "0", b"")
                    assert response(port, "/api/discard") == (204, "text/example", "7", b"discard")
                    assert response(port, "/api/modified") == (304, "text/example", "6", b"cached")
                    assert response(port, "/api/text", "HEAD") == (200, PLAIN, str(len(TEXT)), TEXT)
                disconnect(port)
    assert results[0] == results[1]
    print("release" if release else "debug", len(results[0]), "paired responses OK",
          "(custom, public router exports)" if custom else "(public exports, bytes, framing, disconnect and retry)")


def boundaries():
    # Only inspect handler response paths. Request parsing, admission and
    # three-slot callbacks from the old Rust compiler have no HttpWire.
    def inspect(source):
        assert not re.search(r'\b(?:200|204|302|304|400|404|500)\b|text/plain|application/json|Not Found', source)
        assert not re.search(r'(?:\bbody|->body)\s*=\s*"[^"]*"', source)
    # Mutate the actual sources in memory. A guard that stops reading an
    # affected file or overlooks a restored policy must itself fail.
    def guard(source, mutations):
        inspect(source)
        for change in mutations:
            try:
                inspect(source + "\n" + change)
            except AssertionError:
                continue
            raise AssertionError(("missed policy", change))
    files = [ROOT / "src/codegen/llvm/application-emitter.nx",
             *sorted((ROOT / "src/semantic/application").glob("*.nx"))]
    for file in files:
        guard(file.read_text(), ['return "store i64 404, ptr %status";', 'let body = "gone";'])
    runtime = ROOT / "runtime"
    for name in ("application", "service_http", "service_web", "service_stream",
                 "service_sse", "service_queue", "service_ws", "service_ws_binary"):
        code = (runtime / f"naxus_{name}.c").read_text()
        guard(code, ['out->status = 404;', 'out->body = "gone";'])
        assert not re.search(r"nx_app_match\(|named_match\(|naxus_http_parse_query\(|nx_sse_event\(|nx_ws_start\(", code)
    for file in files:
        assert not re.search(r'["\x27](?:match|app:match|text/event-stream|sec-websocket-key)["\x27]', file.read_text())
    sync = (runtime / "naxus_http.c").read_text()
    inspect(sync[sync.index("static void send_response("):sync.index("static void reject_request(")])
    inspect(sync[sync.index("NaxusHttpResponse response ="):])
    web = (runtime / "naxus_web.c").read_text()
    inspect(web[web.index("static int reply("):web.index("static void handle_request(")])
    # Compile out the direct callbacks used only by the Rust bootstrap.
    # Preprocessing also exercises the guards around the old parser.
    for unit in ("http", "web", "ws", "sse"):
        expanded = subprocess.check_output(["clang", "-E", "-DNX_HTTP_PACKAGE",
                                            runtime / f"naxus_{unit}.c"], text=True)
        own = False
        lines = []
        for line in expanded.splitlines():
            marker = re.match(r'^# \d+ "([^"]+)"', line)
            if marker:
                own = Path(marker[1]).parent == runtime
            elif own:
                lines.append(line)
        active = "\n".join(lines)
        assert "nx_" in active, unit
        if unit in ("http", "web"):
            assert "nx_http_codes" in active
            assert not re.search(r'\b(?:400|413|417|431|500|503)\b|Bad Request|Content Too Large|text/plain', active)
        assert not re.search(r"\b(?:naxus_http_route_param_\w+|nx_ws_next|nx_sse_event|nx_http_unframed)\(", active)
        if unit == "ws":
            assert not re.search(r"\b(?:100[02379]|1011|1014|1048576|MAX_MESSAGE)\b|258EAFA5-|Switching Protocols", active)
        if unit == "sse":
            assert '"data: "' not in active and '"text/event-stream"' not in active
    header = (runtime / "naxus_http_reply.h").read_text()
    prepared, legacy = header.split("#ifndef NX_HTTP_PACKAGE\n// Rust callbacks")
    guard(prepared, ['return 404;', 'out->body = "gone";'])
    assert "code < NX_DISPATCH_FAILED" not in prepared
    assert legacy.rstrip().endswith("#endif")
    print("policy mutations rejected, no handler policy literals in lowering, generation, dispatch or prepared writes")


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
    for before, after in [('body.byteLength()', 'body.byteLength(1)'),
                          ('return 400;', 'return 600;'),
                          ('invalidBody(): string { return "Bad Request";', 'invalidBody(): string { return 12;')]:
        assert source.count(before) == 1
        rules.write_text(source.replace(before, after))
        reject()
    rules.write_text(source)
    print("invalid HTTP arguments, admission metadata, byteLength and reordered HttpWire rejected before generation")


def mutate(work, sdk):
    rules = sdk / "packages/@naxus/http/http-response-rules.nx"
    source = rules.read_text()
    for before, after in [
        ('status: 200.0, body: body, contentType: ""', 'status: 202.0, body: body, contentType: ""'),
        ('status: 404.0, body: ""', 'status: 410.0, body: "gone"'),
        ('status: 500.0, body: ""', 'status: 503.0, body: "retry"'),
        ('"text/plain"', '"text/probe"'), ('"application/json"', '"application/probe"'),
        ('status: 400.0', 'status: 422.0'),
        ('return 400;', 'return 421;'),
        ('invalidLine(): string { return "Bad Request";', 'invalidLine(): string { return "Invalid Line";'),
        ('invalidBody(): string { return "Bad Request";', 'invalidBody(): string { return "invalid input";'),
        ('rejectedBody(): string { return "";', 'rejectedBody(): string { return "early";'),
    ]:
        assert source.count(before) == 1
        source = source.replace(before, after)
    rules.write_text(source)
    for web in (False, True):
        with server(work / f"mutant-{web}", sdk, False, web) as port:
            with socket.create_connection(("127.0.0.1", port), timeout=4) as sock:
                sock.sendall(b"GET\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                with sock.makefile("rb") as stream:
                    first = stream.readline().split()
                    assert first[1] == b"421", first
                    header, body = stream.read().split(b"\r\n\r\n")
                    assert b"Content-Type: text/probe" in header
                    assert first[2:] == ([] if web else [b"Invalid", b"Line"])
                    assert body == (b"early" if web else b"invalid input")
                    assert (b"Content-Length: %d" % len(body)) in header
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
            if release:
                verify(work, sdk, release, False)
            else:
                with check_copies(sdk):
                    verify(work, sdk, release, False)
            verify(work, sdk, release, True)
            for web in (False, True):
                with server(work / f"delegated-{web}-{release}", sdk, release, web, True, True) as port:
                    # HttpCompose enumerates constructor parameters in order.
                    # ApiApplication visits direct imports in reverse order.
                    first, later = ("After", "Before") if web else ("Before", "After")
                    check(port, [("/items/42", 200, PLAIN, b"item"), ("/items/x", 410, PLAIN, b"report retired"),
                                 ("/items/special", 400, PLAIN, b"other"),
                                 ("/" + first.lower(), 200, PLAIN, first.encode()),
                                 ("/" + later.lower(), 410, PLAIN, b"report retired"),
                                 ("/earlier/x", 410, PLAIN, b"report retired")])
            print("mixed controller order and delegation OK")
        reject_invalid(work, sdk)
        protocol = runpy.run_path(str(Path(__file__).with_name("http-protocol.py")))
        router = sdk / "packages/@naxus/http/http-router.nx"
        original = router.read_bytes()
        try:
            protocol["change"](router, "customFirstPass(): boolean { return true;",
                               "customFirstPass(): boolean { return false;")
            for web in (False, True):
                with server(work / f"later-{web}", sdk, False, web, True, True) as port:
                    check(port, [("/before", 200, PLAIN, b"Before"), ("/after", 200, PLAIN, b"After")])
        finally:
            router.write_bytes(original)
        protocol["verify"](work, sdk)
        links = runpy.run_path(str(Path(__file__).with_name("http-stream-links.py")))
        links["verify"](work / "links", sdk)
        tls = runpy.run_path(str(Path(__file__).with_name("http-tls.py")))
        tls["verify"](work / "tls", sdk)
        mutate(work, sdk)
