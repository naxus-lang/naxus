"""Protocol probes for the Native HTTP package. Uses a private SDK and loopback ports."""
from contextlib import contextmanager
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import time

FIXTURE = Path(__file__).with_name("fixtures") / "http-response"
WEB = runpy.run_path(str(FIXTURE.parents[2] / "test-web.py"))


def change(file, old, new):
    data = file.read_text()
    assert data.count(old) == 1, (file, old)
    file.write_text(data.replace(old, new))


@contextmanager
def listener(work, sdk, release, web, streams=False):
    src = work / "src"
    src.mkdir(parents=True)
    name = "streams" if streams else "inputs"
    ctl = name.title() + "Controller"
    entry = f"import {{ {ctl} }} from './{name}-controller.nx';\n"
    shutil.copy(FIXTURE / f"{name}-controller.nx", src)
    if web:
        main = (FIXTURE / "web.nx").read_text()
        main = entry + "\n".join(line for line in main.splitlines() if "Controller" not in line)
    else:
        main = entry + (FIXTURE / "main.nx").read_text().split("\n", 1)[1].replace("Gateway", ctl)
    with socket.socket() as bound:
        bound.bind(("127.0.0.1", 0))
        port = bound.getsockname()[1]
        (src / "main.nx").write_text(main.replace("19080", str(port)))
        dest = work / "out"
        subprocess.run([sdk / "bin/naxus-compiler", "build", src / "main.nx", sdk, dest,
                        *(["--release"] if release else [])], check=True, cwd=work, timeout=90)
        ir = (dest / "main.ll").read_text()
        required = ("sse", "ws", "write_line", "ws_read", "ws_payload", "ws_code", "ws_echo", "ws_next") if streams else (
            "capture", "path_commit", "pairs_begin", "pair", "query", "query_values", "cookie", "set_cookie",
            "encrypted", "parameter_int", "parameter_text")
        for op in required:
            assert "call i64 @nx_app_" + op + "(" in ir, op
        assert "@nx_app_match(" not in ir and "@nx_http_fields = constant" in ir
        if streams:
            assert "@rx.offer.replace(" in ir and "@nx_stream_cancel" in ir
            assert "@rx.shift(" in ir and "@rx.complete(" in ir
        symbols = subprocess.check_output(["nm", dest / "naxus"], text=True)
        for obsolete in ("_nx_sse_event", "_nx_ws_start", "_naxus_http_parse_query", "_nx_app_match"):
            assert obsolete not in symbols, obsolete
        if not streams:
            assert "@nx_app_sse(" not in ir and "@nx_app_ws(" not in ir
    log = work / "events"
    with log.open("wb") as output:
        proc = subprocess.Popen([dest / "naxus"], stderr=output, cwd=work)
        try:
            for _ in range(200):
                assert proc.poll() is None
                try:
                    connect(port).close()
                    break
                except ConnectionRefusedError:
                    time.sleep(.01)
            else:
                raise TimeoutError("listener unavailable")
            yield port, log
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=6)


def connect(port):
    return socket.create_connection(("127.0.0.1", port), timeout=4)


def request(port, path, fields=b"", body=b""):
    with connect(port) as sock, sock.makefile("rb") as stream:
        sock.sendall(f"GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nContent-Length: {len(body)}\r\n".encode()
                     + fields + b"\r\n" + body)
        status, headers = WEB["headers"](stream)
        data = stream.read()
        if "Content-Length" in headers:
            assert int(headers["Content-Length"]) == len(data)
        return status, headers, data


CASES = [
    ("/fixed/items/first", 200, b"literal"),
    ("/number/42", 200, b"integer"),
    ("/number/2147483647", 200, b"integer"),
    ("/number/2147483648", 404, b""),
    ("/number/9223372036854775808", 404, b""),
    ("/number/-1", 404, b""),
    ("/number/+0", 200, b"integer"),
    ("/number/42x", 404, b""),
    ("/number/4%32", 404, b""),
    ("/number/42/more", 404, b""),
    ("/word/" + "x" * (511 - len("/input/word/")), 200, b"x" * (511 - len("/input/word/"))),
    ("/word/abc", 200, b"abc"),
    ("/a+b%2Fc/items/%252F", 200, b"a+b/c|%2F|"),
    ("/%E6%97%A5/items/abc", 200, "日|abc|".encode()),
    ("/a/items/b/more", 200, b"a"),
    ("/a/duplicate/b", 404, b""),
    ("/query?key=a+b&&%6Bey=x%2By%26%3Dz", 200, b"a+b|a b|x+y&=z|next"),
    ("/query?key&key=b=c", 200, b"b=c||b=c|next"),
    ("/query?key=a&key=a%2Bb", 200, b"a%2Bb|a|a+b|next"),
    ("/query?key=%00", 200, b"nul"),
    ("/query?key=a&bad=%FF", 400, b"a"),
    ("/query?key=%Q", 400, b"%Q"),
    ("/rollback", 500, b""),
] + [(f"/a/items/{value}", 404, b"") for value in ("", ".", "%2e.", "%00", "%GG", "%FF", "1/")]


def inputs(work, sdk, release):
    results = []
    for web in (False, True):
        pairs = []
        with listener(work / f"inputs-{web}-{release}", sdk, release, web) as (port, _):
            for path, status, data in CASES:
                code, h, got = request(port, "/input" + path)
                assert (code, got) == (status, data) and "Set-Cookie" not in h, (web, path, code, got)
                pairs.append((code, h["Content-Type"], h["Content-Length"], got))
            # The sync listener bounds the entire target before routing.
            # The web listener can reach the scalar's own 511-byte limit.
            for length in (512 - len("/input/word/"), 511, 512):
                code, h, got = request(port, "/input/word/" + "x" * length)
                expected = (200, b"x" * min(511, length)) if web else (400, b"Bad Request")
                assert (code, got) == expected and "Set-Cookie" not in h, (web, length, code, len(got))
            attrs = "; Path=/input; SameSite=Lax; HttpOnly; Secure; Max-Age="
            cookies = ["one=1; Path=/; SameSite=Lax", "two=2" + attrs + "8",
                       "two=" + attrs + "0; Expires=Thu, 01 Jan 1970 00:00:00 GMT"]
            for fields, result in [(b'Cookie: a=x; id=abc=1\r\nContent-Type: Application/JSON; Charset="UTF-8"\r\n', b"abc=1|json"),
                                   (b"Cookie: id=x; id=y\r\nContent-Type: application/jsonp\r\n", b"|other"),
                                   (b"", b"|other")]:
                code, h, data = request(port, "/input/headers", b"X-Tag: a\r\n" + fields)
                assert code == 200 and data == b"a|" + result and h.get_all("Set-Cookie") == cookies, (code, data, h)
                pairs.append((code, data, cookies))
            code, _, data = request(port, "/input/headers", b"X-Tag: a\r\nX-Tag: b\r\n")
            assert code == 200 and data == (b"a, b||other" if web else b"b||other"), (web, data)
            code, _, data = request(port, "/input/headers", b"X-Tag: set\r\nCookie: id=x\r\nCookie: id=y\r\n")
            if web:
                assert code == 400
            else:
                assert (code, data) == (200, b"set|y|other")
        results.append(pairs)
    assert results[0] == results[1]
    print("release" if release else "debug", len(results[0]), "paired inputs, fields and repeated-header modes OK")


def observe(sdk):
    # Instrument a private runtime. Observe the real queue, cleanup and
    # socket release, with no new callback in the production build.
    runtime = sdk / "runtime"
    service = runtime / "naxus_service_queue.c"
    change(service, "q->previous = c->subscriptions;", 'fprintf(stderr, "subscribe\\n"); q->previous = c->subscriptions;')
    change(service, "nx_stream_cancel(q->words);",
           'fprintf(stderr, "cancel %zu\\n", (size_t)q->words[2]); nx_stream_cancel(q->words); '
           'if (!q->words[3] || q->words[2]) abort();')
    change(service, "return ((Queue *)handle)->words;",
           'if (access == 1) fprintf(stderr, "notify\\n"); if (access == 2) fprintf(stderr, "shift\\n"); return ((Queue *)handle)->words;')
    app = runtime / "naxus_application.c"
    change(app, "    if (c->unsubscribe) {", "    void *queue = c->subscriptions;\n    if (c->unsubscribe) {")
    change(app, "        a->drop(a->ptr);", '        int done = a->ptr == queue; a->drop(a->ptr); if (done) { queue = NULL; fprintf(stderr, "released\\n"); }')
    change(runtime / "naxus_ws.c", "      s->capacity = capacity;",
           '      fprintf(stderr, "grow %zu\\n", total); s->capacity = capacity;')
    change(runtime / "naxus_ws.c", "  free(s);", '  free(s); fprintf(stderr, "socket released\\n");')


def streams(work, sdk, release):
    with listener(work / f"streams-{release}", sdk, release, True, True) as (port, log):
        body = "一\r\n二\r三\n".encode()
        status, h, data = request(port, "/stream/lines", body=body)
        assert status == 200 and h["Content-Type"] == "text/event-stream"
        assert data == "id: 2\nevent: ready\nretry: 0\ndata: 一\ndata: 二\ndata: 三\ndata: \n\ndata: \n\n".encode(), data
        plan = []
        for i in range(3):
            for ws in (False, True):
                with connect(port) as sock, sock.makefile("rb") as stream:
                    if ws:
                        WEB["ws"](sock, stream, b"/stream/socket")
                        sock.sendall(WEB["frame"](129, b"ready"))
                        assert stream.read(7) == b"\x81\x05ready"
                        sock.sendall(WEB["frame"](130, b"\x00\xff"))
                        assert stream.read(4) == b"\x82\x02\x00\xff"
                        frame = WEB["frame"]
                        for i in range(2):
                            sock.sendall(frame(1, b"a") + frame(0, b"a") * 30 + frame(128, b"a"))
                            assert stream.read(34) == b"\x81 " + b"a" * 32
                        plan += ["subscribe", "notify", "grow 5", "grow 6", "grow 12", "grow 24",
                                 "cancel 1", "released", "socket released"]
                    else:
                        sock.sendall(b"GET /stream/pending HTTP/1.1\r\nHost: localhost\r\n\r\n")
                        assert WEB["headers"](stream)[0] == 200
                        assert stream.readline() == b"data: two\n" and stream.readline() == b"\n"
                        plan += ["subscribe"] + ["notify"] * 3 + ["shift", "cancel 1", "released"]
                for _ in range(100):
                    if log.read_text().splitlines() == plan:
                        break
                    time.sleep(.01)
                else:
                    raise AssertionError((plan, log.read_text()))
        # Let the same stream finish normally. Its 2 s sleep also takes us
        # beyond every cancelled deadline. Only this request may drain 3.
        assert request(port, "/stream/pending")[2] == b"data: two\n\ndata: late\n\n"
        plan += ["subscribe"] + ["notify"] * 3 + ["shift", "shift", "cancel 0", "released"]
        assert request(port, "/stream/lines", body=b"x" * 2048)[2].endswith(b"data: " + b"x" * 2048 + b"\n\ndata: \n\n")
    assert log.read_text().splitlines() == plan
    print("release" if release else "debug", "SSE lines and 6 pending disconnects, cancellation before release, no late notifications OK")


def mutate(work, sdk):
    http = sdk / "packages/@naxus/http"
    files = ["http-router.nx", "http-inputs.nx", "http-fields.nx", "http-events.nx", "http-socket.nx"]
    original = {http / name: (http / name).read_bytes() for name in files}
    try:
        change(http / files[0], "fixedFirst(): boolean { return true;", "fixedFirst(): boolean { return false;")
        change(http / files[1], "value, last, ordered)", "value, last, false)")
        change(http / files[2], "if (requested) { return true; }", "if (requested == false) { return true; }")
        change(http / files[1], "if (this.integer(pattern, path) < 0)", "if (this.integer(pattern, path) < 43)")
        change(http / files[1], "if (start + 511 < end) { end = start + 511; }",
               "if (start + 2 < end) { end = start + 2; }")
        for mode in ("web", "http"):
            fields = http / files[2]
            before = ", " if mode == "web" else ""
            change(fields, f'{mode}Separator(): string {{ return "{before}";', f'{mode}Separator(): string {{ return "|";')
        for web in (False, True):
            with listener(work / f"policy-{web}", sdk, False, web) as (port, _):
                assert request(port, "/input/fixed/items/first")[2] == b"fixed|first|"
                assert request(port, "/input/query?key=a+b&key=c")[2] == b"c|a+b|c|next"
                code, headers, data = request(port, "/input/headers", b"X-Tag: a\r\nX-Tag: b\r\n")
                assert (code, data) == (200, b"a|b||other")
                assert headers.get_all("Set-Cookie")[0].endswith("; Secure")
                assert request(port, "/input/number/42")[0] == 404
                assert request(port, "/input/word/abc")[2] == b"ab"
        change(http / files[3], '"data: "', '"sample: "')
        change(http / files[4], 'if (op == 9) { nx_http_ws_echo(10, false); return -1; }',
               'if (op == 9) { return 4001; }')
        change(http / files[4], '"Switching Protocols"', '"Protocol Accepted"')
        # A listener with a larger package limit must accept the upgrade.
        # This does not reserve a maximum-sized buffer for each connection.
        change(http / files[4], "1048576", "1048577")
        # Queue a cookie before rejecting an upgrade. Keep the status fixed
        # and let the package alone choose whether to send the field.
        change(http / files[4], "nx_http_ascii_equal,", "nx_http_set_cookie, nx_http_ascii_equal,")
        change(http / files[4], "nx_http_ws_fail(403, true);",
               'nx_http_set_cookie("probe", "1", "/", "", 0, false, false, "Lax", ""); nx_http_ws_fail(403, true);')
        denied = b"Origin: http://elsewhere\r\n"
        with listener(work / "control-policy", sdk, False, True, True) as (port, _):
            code, headers, _ = request(port, "/stream/socket", denied)
            assert code == 403 and headers.get_all("Set-Cookie") == ["probe=1; Path=/; SameSite=Lax"]
            with connect(port) as sock, sock.makefile("rb") as stream:
                sock.sendall(b"GET /stream/socket HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\n"
                             b"Upgrade: websocket\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                             b"Sec-WebSocket-Version: 13\r\n\r\n")
                assert stream.readline() == b"HTTP/1.1 101 Protocol Accepted\r\n"
                assert stream.readline() == b"Upgrade: websocket\r\n"
                assert stream.readline() == b"Connection: Upgrade\r\n"
                assert stream.readline() == b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n"
                assert stream.readline() == b"\r\n"
                sock.sendall(WEB["frame"](137, b"ping"))
                assert stream.read(4) == b"\x88\x02\x0f\xa1"
        change(http / files[4], 'version != "13"', 'version != "14"')
        change(http / files[4], "nx_http_ws_fail(403, true);", "nx_http_ws_fail(403, false);")
        with listener(work / "stream-policy", sdk, False, True, True) as (port, _):
            code, headers, _ = request(port, "/stream/socket", denied)
            assert code == 403 and "Set-Cookie" not in headers
            assert request(port, "/stream/lines", body=b"hello")[2].endswith(b"sample: hello\n\nsample: \n\n")
            status, _, _ = request(port, "/stream/socket", b"Connection: Upgrade\r\nUpgrade: websocket\r\n"
                                   b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n")
            assert status == 500
    finally:
        for path, data in original.items():
            path.write_bytes(data)
    print("package-only priority, query, repeated field, SSE and WS changes reached the wire")


def verify(work, sdk):
    for release in (False, True):
        inputs(work, sdk, release)
    mutate(work, sdk)
    runtime = sdk / "runtime"
    original = {p: p.read_bytes() for p in (runtime / "naxus_service_queue.c", runtime / "naxus_application.c",
                                           runtime / "naxus_ws.c")}
    try:
        observe(sdk)
        for release in (False, True):
            streams(work, sdk, release)
    finally:
        for path, data in original.items():
            path.write_bytes(data)
