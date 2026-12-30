"""Exercise the self-hosted HTTP listener with a private, short-lived test CA."""
from contextlib import ExitStack
from pathlib import Path
import runpy
import shutil
import socket
import ssl
import subprocess
import time

LINKS = runpy.run_path(str(Path(__file__).with_name("http-stream-links.py")))
WEB = LINKS["WEB"]
connect = LINKS["PROTOCOL"]["connect"]
LIMITS = "this.http.limits(1, 32, 8, 15000);"
TLS = 'this.https.tls("chain.pem", "server.key");'
OPENSSL = next((p for p in (Path("/opt/homebrew/opt/openssl@3/bin/openssl"),
                            Path("/usr/local/opt/openssl@3/bin/openssl")) if p.exists()), "openssl")


def certificates(work):
    # Clients trust only the root. A successful connection needs the
    # intermediate certificate sent by the server, in the right order.
    def run(*args):
        subprocess.run([OPENSSL, *args], cwd=work, check=True, timeout=10, stderr=subprocess.PIPE)

    for name, issuer in (("root", None), ("intermediate", "root"), ("server", "intermediate")):
        options = ["req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                   "-nodes", "-keyout", name + ".key", "-subj", "/CN=" + name]
        if issuer is None:
            run(*options, "-x509", "-days", "1", "-out", "root.pem",
                "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign")
            continue
        run(*options, "-out", name + ".csr")
        usage = ("basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign\n"
                 if name == "intermediate" else
                 "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                 "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost\n")
        (work / "extensions").write_text(usage + "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
        run("x509", "-req", "-in", name + ".csr", "-CA", issuer + ".pem", "-CAkey", issuer + ".key",
            "-CAcreateserial", "-days", "1", "-extfile", "extensions", "-out", name + ".pem")
    (work / "chain.pem").write_bytes((work / "server.pem").read_bytes() + (work / "intermediate.pem").read_bytes())


def configure(src, statements):
    (src / "http-config.nx").write_text(f"""import {{ HttpOptions, HttpsOptions }} from '@naxus/http';

class HttpConfig {{
  constructor(private http: HttpOptions, private https: HttpsOptions) {{}}

  configure(): void {{
    {statements}
  }}
}}
""")


def refuse(app, work):
    # The executable is unchanged. Missing, malformed and unrelated files
    # must all fail at startup before accepting a plaintext connection.
    for name, replacement in (("chain.pem", None), ("chain.pem", "extensions"),
                              ("server.key", None), ("server.key", "intermediate.key")):
        original = work / name
        saved = work / (name + ".saved")
        original.rename(saved)
        try:
            if replacement:
                shutil.copyfile(work / replacement, original)
            assert subprocess.run([app], cwd=work, timeout=4).returncode == 1
        finally:
            saved.replace(original)


def exchange(app, work, port, routes):
    ctx = ssl.create_default_context(cafile=str(work / "root.pem"))
    with subprocess.Popen([app], cwd=work) as server, ExitStack() as stack:
        try:
            for _ in range(250):
                assert server.poll() is None
                try:
                    stalled = stack.enter_context(connect(port))
                    break
                except ConnectionRefusedError:
                    time.sleep(.01)
            else:
                raise TimeoutError("TLS listener unavailable")
            stalled.sendall(b"\x16\x03")  # Leave a handshake waiting on the sole worker.

            def peer(context=ctx):
                raw = stack.enter_context(connect(port))
                sock = stack.enter_context(context.wrap_socket(raw, server_hostname="localhost"))
                return sock, stack.enter_context(sock.makefile("rb"))

            with connect(port) as plain:
                plain.sendall(b"GET /api/health HTTP/1.1\r\nHost: localhost\r\n\r\n")
                try:
                    assert not plain.recv(1)
                except ConnectionResetError:
                    pass
            if "events" in routes:
                events, stream = peer()
                events.sendall(b"GET /feed/events HTTP/1.1\r\nHost: localhost\r\n\r\n")
                assert WEB["headers"](stream)[0] == 200
                assert stream.readline() == b"data: connected\n" and stream.readline() == b"\n"
            for name, opcode, data in (("echo", 129, b"hi"), ("binary", 130, b"\x00\xff")):
                if name in routes:
                    sock, frames = peer()
                    WEB["ws"](sock, frames, b"/feed/" + name.encode())
                    sock.sendall(WEB["frame"](opcode, data))
                    assert frames.read(4) == bytes([opcode, len(data)]) + data
            # An independent pipelined request must complete while the
            # handshake and any active streams are still waiting.
            tls12 = ssl.create_default_context(cafile=str(work / "root.pem"))
            tls12.maximum_version = ssl.TLSVersion.TLSv1_2
            sock, replies = peer(tls12)
            assert sock.version() == "TLSv1.2"
            sock.sendall(b"POST /api/echo HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n"
                         b"3\r\nabc\r\n0\r\n\r\nGET /api/health HTTP/1.1\r\nHost: localhost\r\n\r\n")
            for expected in (b"abc", b"ok"):
                status, fields = WEB["headers"](replies)
                assert status == 200 and replies.read(int(fields["Content-Length"])) == expected
                assert fields.get_all("Set-Cookie", []) == ([
                    "a=one; Path=/; SameSite=Lax; HttpOnly; Secure",
                    "b=two; Path=/; SameSite=Lax; Secure",
                ] if expected == b"abc" else [])
            if "events" in routes:
                assert stream.readline() == b"data: tick\n"
            if "binary" in routes:
                # The macOS system Python can be built without TLS 1.3.
                response = subprocess.check_output([
                    OPENSSL, "s_client", "-quiet", "-tls1_3", "-verify_return_error",
                    "-CAfile", "root.pem", "-verify_hostname", "localhost",
                    "-servername", "localhost", "-connect", f"127.0.0.1:{port}"],
                    input=b"GET /api/health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n",
                    cwd=work, stderr=subprocess.PIPE, timeout=5)
                assert response.startswith(b"HTTP/1.1 200 ") and response.endswith(b"\r\n\r\nok")
            server.terminate()
            assert server.wait(timeout=5) == 0
        finally:
            if server.poll() is None:
                server.kill()


def verify(work, sdk):
    work.mkdir(mode=0o700)
    certificates(work)
    for release in (False, True):
        for case in ("plain", "sse", "text", "both"):
            routes = LINKS["CASES"][case]
            src = work / f"{case}-{release}"
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
                LINKS["application"](src, routes, port)
                LINKS["PROTOCOL"]["change"](src / "api-controller.nx", '    return Http.ok(req.body);',
                    '    Http.setCookie("a", "one", true);\n    Http.setCookie("b", "two", false);\n    return Http.ok(req.body);')
                if case == "both":
                    # An ordinary request method and the queued SSE route
                    # both use the application failure path.
                    (src / "labels.nx").write_text('class Labels { health(): string { return "ok"; } }\n')
                    controller = src / "api-controller.nx"
                    controller.write_text("import { Labels } from './labels.nx';\n" + controller.read_text())
                    change = LINKS["PROTOCOL"]["change"]
                    change(controller, "class ApiController {",
                           "class ApiController {\n  constructor(private labels: Labels) {}")
                    change(controller, 'health() {\n    return Http.ok("ok");',
                           'health() {\n    return Http.ok(this.labels.health());')
                bind = 'this.http.bind("127.0.0.1"); ' if case == "both" else ""
                configure(src, bind + LIMITS + " " + TLS)
                proc = LINKS["compile_app"](src, sdk, src / "out", release)
                assert proc.returncode == 0, proc
                LINKS["inspect"](src / "out", proc.stderr, routes, False, False, tls=True)
                if case == "both":
                    ir = (src / "out/main.ll").read_text()
                    assert "@Labels.health" in ir and "@rx.send(" in ir
                    assert ir.count("declare void @nx_app_abort(ptr)") == 1
            app = src / "out/naxus"
            if case == "plain":
                refuse(app, work)
            exchange(app, work, port, routes)
        print("release" if release else "debug", "TLS 1.2/1.3, HTTPS, SSE, WSS, mixed streams, chain, refusal and shutdown OK")

    # Importing and injecting the type alone must not select a provider.
    src = work / "options"
    routes = LINKS["CASES"]["sse"]
    LINKS["application"](src, routes, port)
    record = sdk / "runtime/naxus_web_tls.txt"
    saved = record.read_bytes()
    record.unlink()
    try:
        configure(src, LIMITS)
        proc = LINKS["compile_app"](src, sdk, src / "unused", False)
        assert proc.returncode == 0, proc
        LINKS["inspect"](src / "unused", proc.stderr, routes, False, False)
        configure(src, LIMITS + TLS)
        proc = LINKS["compile_app"](src, sdk, src / "missing", False)
        assert proc.returncode == 1 and "invalid SDK runtime provider" in proc.stdout, proc
        assert "link\t" not in proc.stderr
    finally:
        record.write_bytes(saved)

    for i, statements in enumerate((TLS, TLS + LIMITS, LIMITS + TLS + TLS,
                                    LIMITS + TLS.replace("https", "http"),
                                    LIMITS + 'this.https.tls("chain.pem");',
                                    LIMITS + 'this.https.tls("chain.pem", "server.key", "extra");',
                                    LIMITS + 'this.https.tls("chain.pem", 1);',
                                    LIMITS + 'this.https.tls("", "server.key");')):
        configure(src, statements)
        proc = LINKS["compile_app"](src, sdk, src / f"bad-{i}", False)
        assert proc.returncode == 1 and "unsupported provider configuration" in proc.stdout, proc
        assert "link\t" not in proc.stderr
    configure(src, LIMITS + TLS)
    LINKS["PROTOCOL"]["change"](src / "http-config.nx", "HttpOptions, HttpsOptions } from '@naxus/http';",
                               "HttpOptions } from '@naxus/http';\nimport { HttpsOptions } from '@naxus/http/https-options';")
    proc = LINKS["compile_app"](src, sdk, src / "private", False)
    assert proc.returncode == 1 and "unknown export @naxus/http/https-options HttpsOptions" in proc.stdout, proc
    assert "link\t" not in proc.stderr
    print("unused and missing TLS provider, invalid option order, receiver and paths OK")
