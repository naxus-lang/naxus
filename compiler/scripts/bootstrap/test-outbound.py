"""Drive the actual Native API against isolated, scripted HTTP/1.1 peers."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from http.client import HTTPConnection
import os
from pathlib import Path
import resource
import runpy
import shutil
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

HERE = Path(__file__).resolve().parent
TLS = runpy.run_path(str(HERE / "http-tls.py"))
FIXTURE = HERE / "fixtures/outbound"
OK = b'{"keys":[]}'
CRLF = b"\r\n"


def response(body=OK, mime=b"application/json", extra=b""):
    return (b"HTTP/1.1 200 OK\r\nContent-Type: " + mime + b"\r\n" + extra +
            b"Content-Length: %d\r\n\r\n" % len(body) + body)


def context(folder):
    folder.mkdir()
    TLS["certificates"](folder)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(folder / "chain.pem", folder / "server.key")
    return ctx


def bound_descriptors():
    # This child alone handles more exchanges than its descriptor budget.
    # A leaked resolver pipe per request must prevent a later recovery.
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == resource.RLIM_INFINITY or soft > 48:
        resource.setrlimit(resource.RLIMIT_NOFILE, (48, hard))


@contextmanager
def serve(app, work, port):
    trust = work / "empty"
    trust.mkdir(exist_ok=True)
    env = dict(os.environ, SSL_CERT_FILE=str(work / "trusted/root.pem"), SSL_CERT_DIR=str(trust))
    proc = subprocess.Popen([app], cwd=work, env=env, preexec_fn=bound_descriptors,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        until = monotonic() + 5
        while True:
            try:
                assert request(port, "health") == b"ok"
                break
            except ConnectionRefusedError:
                if proc.poll() is not None or monotonic() >= until:
                    raise
                sleep(.02)
        yield proc
    finally:
        proc.terminate()
        try:
            output, _ = proc.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        assert proc.returncode == 0, proc.returncode
        assert all(value not in output for value in (b"fixture-only", b"client_secret", b"private-value"))


def request(port, route, data=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        conn.request("GET" if data is None else "POST", "/api/" + route, data,
                     {"Host": "ignored.invalid", "Cookie": "private-value",
                      "Authorization": "Bearer private-value", "Connection": "close"})
        reply = conn.getresponse()
        body = reply.read()
        assert reply.status == 200, (route, reply.status)
        return body
    finally:
        conn.close()


def authorization(port):
    for data, status in [(b"//other.example?code=a&b +%\r\n", 302), (b"a" * 2048, 400)]:
        conn = HTTPConnection("127.0.0.1", port, timeout=8)
        try:
            conn.request("POST", "/api/authorize", data, {"Host": "ignored.invalid"})
            reply = conn.getresponse()
            reply.read()
            assert reply.status == status, (reply.status, status)
            locations = [v for k, v in reply.getheaders() if k.lower() == "location"]
            expected = "https://fixed.example/start?a=first&next=%2F%2Fother.example%3Fcode%3Da%26b+%2B%25%0D%0A"
            assert locations == ([expected] if status == 302 else []), locations
        finally:
            conn.close()


def read_request(sock, target, path, form):
    with sock.makefile("rb") as stream:
        verb = b"GET" if form is None else b"POST"
        assert stream.readline() == verb + b" " + path + b" HTTP/1.1" + CRLF
        fields = []
        while True:
            line = stream.readline()
            if line == CRLF:
                break
            assert line.endswith(CRLF)
            fields.append(line[:-2].lower())
        origin = b"localhost" if isinstance(sock, ssl.SSLSocket) else b"127.0.0.1"
        expected = [b"host: " + origin + b":%d" % target, b"accept: application/json", b"connection: close"]
        if form is not None:
            expected += [b"content-type: application/x-www-form-urlencoded", b"content-length: %d" % len(form)]
            assert stream.read(len(form)) == form
        assert sorted(fields) == sorted(expected)


def released(peer, seconds=1.5):
    peer.settimeout(seconds)
    try:
        assert peer.recv(1) == b""
    except (ConnectionResetError, ssl.SSLEOFError):
        pass


def client_hello(raw):
    with raw.makefile("rb") as stream:
        header = stream.read(5)
        assert len(header) == 5 and header[0] == 22
        size = int.from_bytes(header[3:], "big")
        body = stream.read(size)
        assert len(body) == size and body.startswith(b"\x01")


def check(app, work, port, listener, good, other):
    target = listener.getsockname()[1]
    names = []
    good.set_servername_callback(lambda sock, name, ctx: names.append(name))
    listener.settimeout(4)
    with serve(app, work, port) as process, ThreadPoolExecutor(max_workers=1) as pool:
        def exchange(reply, expected, route="keys", data=None, form=None, ctx=good,
                     reject=False, path=b"/keys", truncated=False):
            future = pool.submit(request, port, route, data)
            with listener.accept()[0] as raw:
                raw.settimeout(4)
                if ctx:
                    # Never accept a second or cleartext request after TLS failure.
                    assert raw.recv(1, socket.MSG_PEEK) == b"\x16"
                if reject:
                    try:
                        with ctx.wrap_socket(raw, server_side=True) as peer:
                            released(peer)
                    except ssl.SSLError:
                        pass
                else:
                    with ctx.wrap_socket(raw, server_side=True) if ctx else raw as peer:
                        read_request(peer, target, path, form)
                        if isinstance(reply, tuple):
                            for piece in reply:
                                peer.sendall(piece)
                        else:
                            peer.sendall(reply)
                        if not truncated:
                            released(peer)
            actual = future.result(timeout=6)
            assert actual == expected, (route, len(actual), len(expected), actual[:30] if len(actual) < 36 else b"")

        def recover():
            exchange(response(), OK)
            assert names[-1] == "localhost"

        recover()
        authorization(port)
        assert request(port, "invalid") == b"invalid"
        assert request(port, "token", b"a" * 16385) == b"size"
        assert request(port, "token", b"+" * 5500) == b"size"
        prefix, suffix = b"code=", b"&client_secret=fixture-only"
        limit = b"x" * (16384 - len(prefix) - len(suffix))
        exchange(response(), OK, "token", limit, prefix + limit + suffix, path=b"/token")
        exchange(response(), OK, "token", "a+b &=%日本".encode(),
                 b"code=a%2Bb+%26%3D%25%E6%97%A5%E6%9C%AC&client_secret=fixture-only", path=b"/token")
        exchange(response(), OK, "token", b"a\x00b\r\n", prefix + b"a%00b%0D%0A" + suffix, path=b"/token")
        exchange(response(), OK, "public", path=b"/api/tags")
        exchange(response(), OK, "local", ctx=None, path=b"/api/tags")
        exchange(response(mime=b'application/json; charset="UTF-8"'), OK)
        for route, ctx in [("name", good), ("keys", other)]:
            exchange(None, b"io", route, ctx=ctx, reject=True)
            recover()

        # An endpoint speaking plaintext on the configured port must never
        # receive the form, either on the first connection or on a retry.
        future = pool.submit(request, port, "token", b"once")
        with listener.accept()[0] as raw:
            raw.settimeout(3)
            client_hello(raw)
            raw.sendall(response())
            # OpenSSL may send a fatal TLS alert before shutdown.
            with suppress(ConnectionResetError), raw.makefile("rb") as stream:
                alert = stream.read(5)
                if alert:
                    assert len(alert) == 5 and alert[0] == 21 and alert[3:] == b"\x00\x02", alert
                    assert stream.read(2).startswith(b"\x02")
                    assert stream.read(1) == b""
            released(raw)
        assert future.result(timeout=3) == b"io"
        recover()

        redirect = (b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:%d/never\r\n"
                    b"Content-Length: 0\r\n\r\n" % target)
        exchange(redirect, b"redirect", "token", b"once", b"code=once&client_secret=fixture-only", path=b"/token")
        recover()
        # A same-origin HTTPS redirect must not replay a POST either.
        for code in (307, 308):
            redirect = (b"HTTP/1.1 %d Redirect\r\nLocation: https://localhost:%d/never\r\n"
                        b"Content-Length: 0\r\n\r\n" % (code, target))
            exchange(redirect, b"status", "token", b"once", prefix + b"once" + suffix, path=b"/token")
            recover()
        chunked = (b"HTTP/1.1 200 OK\r\nContent-Type: Application/JSON; charset=UTF-8\r\n"
                   b"Transfer-Encoding: chunked\r\n\r\n")
        text = '["日"]'.encode()
        exchange((chunked[:-2], chunked[-2:], b"3\r\n" + text[:3] + CRLF,
                  b"4\r\n" + text[3:] + b"\r\n0\r\n\r\n"), text)
        edge = b'["' + b"x" * (262144 - 4) + b'"]'
        exchange(response(edge), edge)
        padding = 32768 - (len(response(extra=b"X: \r\n")) - len(OK))
        exchange(response(extra=b"X: " + b"x" * padding + CRLF), OK)
        for raw, error in [
            (response(extra=b"X: " + b"x" * (padding + 1) + CRLF), b"size"),
            (response(extra=b"Content-Type: application/json\r\n"), b"protocol"),
            (response(mime=b"text/plain"), b"type"),
            (response(b'{"error":"private-value"}').replace(b"200 OK", b"403 Forbidden"), b"status"),
            (response(b"false"), b"protocol"),
            (response(b"{}garbage"), b"protocol"),
            (response(b"{}\x00"), b"protocol"),
            (response(b'["\xff"]'), b"protocol"),
            (response(extra=b"Content-Length: 11\r\n"), b"protocol"),
            (response(extra=b"Transfer-Encoding: chunked\r\n"), b"protocol"),
            (response(extra=b"Content-Encoding: gzip\r\n"), b"protocol"),
            (response(extra=b"Content-Length : 11\r\n"), b"protocol"),
            (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 262145\r\n\r\n", b"size"),
            (response().replace(b"Length: 11", b"Length: 18446744073709551618"), b"size"),
            (b"HTTP/1.1 200 OK\r\nX: " + b"x" * 32768, b"size"),
            (chunked + b"40001\r\n", b"size"),
            (chunked + b"2\r\n{}\r\n0\r\nTrailer: x\r\n\r\n", b"protocol"),
        ]:
            exchange(raw, error)
            recover()
        exchange(response()[:-1], b"io", truncated=True)
        recover()
        exchange(response()[:-1], b"io", "token", b"once", b"code=once" + suffix, path=b"/token", truncated=True)
        recover()

        # One listener worker. An incomplete reply must not block health or
        # an independent exchange. The client, not the upstream, cancels.
        for handshake in (True, False, False, False):
            with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
                client.sendall(b"GET /api/keys HTTP/1.1\r\nHost: localhost\r\n\r\n")
                with listener.accept()[0] as raw:
                    raw.settimeout(3)
                    with raw if handshake else good.wrap_socket(raw, server_side=True) as peer:
                        if handshake:
                            client_hello(peer)
                        else:
                            read_request(peer, target, b"/keys", None)
                            peer.sendall(response()[:-2])
                        assert request(port, "health") == b"ok"
                        recover()
                        client.close()
                        released(peer)
            recover()

        # A later fragment must not reset the original end-to-end deadline.
        start = monotonic()
        future = pool.submit(request, port, "keys")
        with listener.accept()[0] as raw, good.wrap_socket(raw, server_side=True) as peer:
            read_request(peer, target, b"/keys", None)
            sleep(2)
            peer.sendall(response()[:-2])
            released(peer, 4.5)
            assert future.result(timeout=1) == b"timeout"
            assert 4.6 <= monotonic() - start < 6.5
        recover()
        assert process.poll() is None
        listener.settimeout(.15)
        try:
            with listener.accept()[0]:
                raise AssertionError("unexpected connection")
        except socket.timeout:
            pass


def compile_probe(src, sdk, dest, release, outgoing=True, incoming=False):
    proc = TLS["LINKS"]["compile_app"](src, sdk, dest, release)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    trace = (proc.stdout + proc.stderr).splitlines()
    link, = [line.split("\t") for line in trace if line.startswith("link\t")]
    assert link.count("-lssl") == link.count("-lcrypto") == int(outgoing or incoming)
    assert link.count("-DNX_REQUEST_NET") == int(outgoing)
    assert link.count("-DNX_WEB_TLS") == int(incoming)
    assert sum(arg.endswith("/naxus_async.c") for arg in link) == int(outgoing)
    return dest / "naxus"


def check_unused(work, sdk):
    # Link-time removal alone does not prevent loading and parsing a public
    # module's imports. Existing HTTP users must keep their original inputs.
    src = work / "server-only"
    src.mkdir()
    entry = src / "main.nx"
    for name, package in [("RequestPermit", "http/request-io"), ("HttpResponse", "http")]:
        entry.write_text(f"import {{ {name} }} from '@naxus/{package}';\n"
                         'class App { run() { console.log("ok"); return 0.0; } }\n')
        files = subprocess.check_output([sdk / "bin/naxus-compiler", "sources", entry, sdk / "packages"],
                                        cwd=src, text=True, timeout=30).splitlines()
        assert any("/@naxus/http/" in file for file in files)
        assert not any("/@naxus/http-client/" in file for file in files)


def check_document(work, sdk, release):
    # A caller parsing a decoded document alone still needs the common
    # validation runtime. It must not pull in the outbound TLS client.
    src = work / ("document-release" if release else "document-debug")
    src.mkdir()
    (src / "main.nx").write_text("""import { JsonDocument } from '@naxus/http-client';
import { nx_io_decode } from '@naxus/io/io-ffi';

class App {
  run() {
    let data = new Array<u8, 2> {};
    data[0] = u8(91);
    data[1] = u8(93);
    let doc = new JsonDocument { handle: nx_io_decode(data.slice(0, 2), 0) };
    console.log(doc.read());
    return 0.0;
  }
}
""")
    program = compile_probe(src, sdk, src / "out", release, outgoing=False)
    assert subprocess.check_output([program], cwd=src, timeout=10).strip() == b"[]"


def check_provider(work, sdk, src):
    # Leave the caller's SDK untouched. An absent provider must fail before
    # linking a sending application, even when the listener also has TLS.
    private = work / "sdk"
    private.mkdir()
    for folder in ("bin", "lib"):
        (private / folder).symlink_to(sdk / folder, target_is_directory=True)
    shutil.copytree(sdk / "packages", private / "packages")
    shutil.copytree(sdk / "runtime", private / "runtime",
                    ignore=shutil.ignore_patterns("naxus_request_net.txt"))
    proc = TLS["LINKS"]["compile_app"](src, private, src / "missing", False)
    assert proc.returncode == 1 and "invalid SDK runtime provider" in proc.stdout, proc
    assert "request_net" in proc.stdout and "link\t" not in proc.stderr
    return private


def main(sdk):
    with TemporaryDirectory() as tmp, socket.socket() as listener:
        work = Path(tmp)
        check_unused(work, sdk)
        good, other = context(work / "trusted"), context(work / "untrusted")
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        for release in (False, True):
            check_document(work, sdk, release)
            src = work / ("release" if release else "debug")
            shutil.copytree(FIXTURE, src)
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
                for file in src.glob("*.nx"):
                    file.write_text(file.read_text().replace("19080", str(port)).replace(
                        "19081", str(listener.getsockname()[1])))
                app = compile_probe(src, sdk, src / "out", release)
                if release:
                    # Exercise the standard project entry and automatic API
                    # controller discovery with the new SDK package as well.
                    project = work / "project"
                    (project / "src").mkdir(parents=True)
                    (project / "naxus.toml").write_text('name="outbound"\nversion="1"\n')
                    for file in src.glob("*.nx"):
                        shutil.copyfile(file, project / "src" / file.name)
                    entry = project / "src/main.nx"
                    entry.write_text("".join(line for line in entry.read_text().splitlines(True)
                                             if "ProbeController" not in line))
                    for args in (["check"], ["build", "--release"]):
                        subprocess.run([sdk / "bin/naxus", *args], cwd=project, check=True, timeout=60)
                    app = project / "out/release/outbound"
            check(app, work, port, listener, good, other)
            print(src.name, "outbound HTTPS, bounds, cancellation and recovery passed")

        # The two TLS roles share libraries. Importing the outbound types
        # and validating configuration alone requires no network provider.
        TLS["configure"](src, TLS["LIMITS"] + " " + TLS["TLS"])
        compile_probe(src, sdk, src / "both", True, incoming=True)
        private = check_provider(work, sdk, src)
        TLS["configure"](src, TLS["LIMITS"])
        (src / "probe.nx").write_text("""import { PublicJson, SignInHttps } from '@naxus/http-client';

class Probe {
  config(): string {
    let api = new PublicJson {};
    if (api.valid("localhost", 443)) { return "ok"; }
    return "error";
  }
}
""")
        (src / "probe-controller.nx").write_text("""import { Controller, Get } from '@naxus/http';
import { Probe } from './probe.nx';

@Controller("/api")
class ProbeController {
  constructor(private probe: Probe) {}

  @Get("/config")
  config() { return Http.ok(this.probe.config()); }
}
""")
        compile_probe(src, private, src / "unused", False, outgoing=False)
        for name, symbol in [("request-net-ffi", "RequestNet"), ("json-exchange", "JsonExchange")]:
            spec = "@naxus/http-client/" + name
            probe = src / "probe.nx"
            original = probe.read_text()
            probe.write_text(f"import {{ {symbol} }} from '{spec}';\n" + original)
            proc = TLS["LINKS"]["compile_app"](src, sdk, src / name, False)
            assert proc.returncode == 1 and f"unknown export {spec} {symbol}" in proc.stdout, proc
            assert "link\t" not in proc.stderr
            probe.write_text(original)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    main(Path(sys.argv[1]).resolve())
