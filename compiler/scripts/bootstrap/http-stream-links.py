"""Observe the actual link, binary and wire for each optional HTTP feature."""
from pathlib import Path
import os
import re
import runpy
import shutil
import socket
import subprocess
import time

HERE = Path(__file__).resolve().parent
PROTOCOL = runpy.run_path(str(HERE / "http-protocol.py"))
WEB = PROTOCOL["WEB"]
EXAMPLE = HERE.parents[1] / "examples/web"
# Select by route, leaving all the other imports in the controller intact.
CASES = {"plain": (), "sse": ("events",), "queue": ("updates",), "text": ("echo",),
         "binary": ("binary",), "both": ("events", "updates", "echo", "binary")}


def application(src, routes, port):
    shutil.copytree(EXAMPLE, src)
    main = src / "main.nx"
    PROTOCOL["change"](main, "listen(19084)", f"listen({port})")
    feed = src / "feed-controller.nx"
    if not routes:
        main.write_text("".join(line for line in main.read_text().splitlines(True) if "FeedController" not in line))
        feed.unlink()
        return
    header, *methods = re.split(r"(?=^  @)", feed.read_text().rstrip()[:-1], flags=re.M)
    chosen = [m for m in methods if any(f'("/{name}")' in m.splitlines()[0] for name in routes)]
    assert len(chosen) == len(routes)
    feed.write_text(header + "".join(chosen) + "}\n")


def inspect(dest, trace, routes, platform, shared, tls=False):
    ir = (dest / "main.ll").read_text()
    binary = dest / "naxus"
    symbols = subprocess.check_output(["nm", "-gU", binary], text=True)
    deps = subprocess.check_output(["otool", "-L", binary], text=True)
    links = [line.split("\t") for line in trace.splitlines() if line.startswith("link\t")]
    assert len(links) == 1
    args = [Path(x).name for x in links[0]]
    events = "events" in routes or "updates" in routes
    ws = "echo" in routes or "binary" in routes
    crypto = (ws and not platform) or shared or tls
    assert ir.count("call void @nx_web_tls(") == int(tls)
    if tls:
        assert ir.index("call void @nx_web_limits(") < ir.index("call void @nx_web_tls(") < ir.index("call double @nx_web_serve(")
    assert symbols.count(" _nx_web_tls\n") == int(tls)
    assert args.count("naxus_web.c") == 1
    assert args.count("-DNX_WEB_TLS") == args.count("-lssl") == int(tls), args
    for op, active in [("sse", events), ("buffer", "updates" in routes), ("ws", ws),
                       ("ws_binary", "binary" in routes), ("ws_send_bytes", "binary" in routes)]:
        assert (f"call i64 @nx_app_{op}(" in ir) == active, (dest, op)
        assert symbols.count(f" _nx_app_{op}\n") == int(active), (dest, op)
    for prefix, active in [("_nx_sse_", events), ("_nx_ws_", ws), ("_nx_sha1_base64", ws)]:
        assert (prefix in symbols) == active, (dest, prefix)
    for unit, active in [("sse", events), ("service_sse", events), ("service_queue", "updates" in routes),
                         ("ws", ws), ("service_ws", ws), ("service_ws_binary", "binary" in routes),
                         ("service_stream", events or ws), ("digest_openssl", ws and not platform)]:
        assert args.count(f"naxus_{unit}.c") == int(active), (dest, unit, args)
    assert args.count("platform.o") == int(ws and platform)
    assert "-DNX_WS_BINARY" not in args and args.count("-lcrypto") == int(crypto), args
    assert deps.count("libcrypto.") == int(crypto) and deps.count("libssl.") == int(tls), deps
    assert ("_EVP_" in subprocess.check_output(["nm", "-u", binary], text=True)) == (ws and not platform)


def exchange(port, routes):
    request = PROTOCOL["request"]
    assert request(port, "/api/health")[2] == b"ok"
    if "events" in routes:
        with PROTOCOL["connect"](port) as sock, sock.makefile("rb") as stream:
            sock.sendall(b"GET /feed/events HTTP/1.1\r\nHost: localhost\r\n\r\n")
            assert WEB["headers"](stream)[0] == 200
            assert stream.readline() == b"data: connected\n" and stream.readline() == b"\n"
    if "updates" in routes:
        assert request(port, "/feed/updates")[2] == (
            b"id: 1\nevent: ready\nretry: 2000\ndata: connected\n\ndata: one\n\ndata: two\n\n")
    for route in ("echo", "binary"):
        if route in routes:
            with PROTOCOL["connect"](port) as sock, sock.makefile("rb") as stream:
                WEB["ws"](sock, stream, b"/feed/" + route.encode())
                sock.sendall(WEB["frame"](130, b"\x00\xff") + WEB["frame"](129, b"hi"))
                # messages() preserves either opcode. Only binaryMessages()
                # selects the dedicated frame borrow and rejects text.
                assert stream.read(4) == b"\x82\x02\x00\xff"
                assert stream.read(4) == (b"\x81\x02hi" if route == "echo" else b"\x88\x02\x03\xeb")
            # A control frame can interrupt a fragmented data message. A
            # subsequent, shorter payload must reuse only its own bytes.
            with PROTOCOL["connect"](port) as sock, sock.makefile("rb") as stream:
                WEB["ws"](sock, stream, b"/feed/" + route.encode())
                frame = WEB["frame"]
                opcode = 1 if route == "echo" else 2
                data = "日本語".encode() if opcode == 1 else b"\xff\0\x80"
                sock.sendall(frame(opcode, data[:1]) + frame(137, b"!") + frame(138, b"?")
                             + frame(128, data[1:]) + frame(128 + opcode, b""))
                assert stream.read(3) == b"\x8a\x01!"
                assert stream.read(len(data) + 2) == bytes([128 + opcode, len(data)]) + data
                assert stream.read(2) == bytes([128 + opcode, 0])
                # Exercise both extended-length encodings and a later
                # short message within the same connection.
                for n, width, tag in ((126, 2, 126), (65536, 8, 127), (3, 0, 3)):
                    content = b"a" * n
                    sock.sendall(frame(128 + opcode, content))
                    assert stream.read(2) == bytes([128 + opcode, tag])
                    if width:
                        assert int.from_bytes(stream.read(width), "big") == n
                    assert stream.read(n) == content
                sock.sendall(frame(136, b"\x03\xe8bye"))
                assert stream.read(7) == b"\x88\x05\x03\xe8bye"
            # Invalid control headers are rejected before any payload;
            # oversized messages stop before allocating the advertised size.
            for header, status in [(b"\x09\x80", 1002), (b"\x89\xfe", 1002),
                                   (b"\x82\xff" + (1048577).to_bytes(8, "big") + b"mask", 1009)]:
                with PROTOCOL["connect"](port) as sock, sock.makefile("rb") as stream:
                    WEB["ws"](sock, stream, b"/feed/" + route.encode())
                    sock.sendall(header)
                    assert stream.read(4) == b"\x88\x02" + status.to_bytes(2, "big"), header
            for op, payload, status in [(128, b"", 1002), (136, b"x", 1002), (136, b"\x03\xed", 1002),
                                        (136, b"\x03\xe8\xff", 1007), (129, b"\xff", 1007)]:
                with PROTOCOL["connect"](port) as sock, sock.makefile("rb") as stream:
                    WEB["ws"](sock, stream, b"/feed/" + route.encode())
                    sock.sendall(WEB["frame"](op, payload))
                    assert stream.read(4) == b"\x88\x02" + status.to_bytes(2, "big"), (op, payload)
    assert request(port, "/api/health")[2] == b"ok"


def compile_app(src, sdk, dest, release):
    args = [sdk / "bin/naxus-compiler", "build", src / "main.nx", sdk, dest]
    if release:
        args.append("--release")
    return subprocess.run(args, cwd=src, env=dict(os.environ, NAXUS_BOOTSTRAP_TRACE="1"),
                          capture_output=True, text=True, timeout=90)


def build(work, sdk, name, release, platform=False, shared=False, error=None):
    routes = CASES[name]
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
        application(work, routes, port)
        proc = compile_app(work, sdk, work / "out", release)
        if error:
            assert proc.returncode == 1 and error in proc.stdout and "link\t" not in proc.stderr, proc
            return
        assert proc.returncode == 0, proc
        inspect(work / "out", proc.stderr, routes, platform, shared)
    server = subprocess.Popen([work / "out/naxus"], cwd=work)
    try:
        for _ in range(200):
            assert server.poll() is None
            try:
                PROTOCOL["connect"](port).close()
                break
            except ConnectionRefusedError:
                time.sleep(.01)
        else:
            raise TimeoutError("listener unavailable")
        exchange(port, routes)
    finally:
        if server.poll() is None:
            server.terminate()
        assert server.wait(timeout=6) == 0


def reject_arguments(work, sdk):
    src = work / "invalid"
    application(src, CASES["both"], 19084)
    feed = src / "feed-controller.nx"
    original = feed.read_text()
    for old, new in [
        ("messages()", "messages(1)"), ("binaryMessages()", "binaryMessages(1)"),
        ("send(message)", "send(1)"), ("send(message)", "send(message, message)"),
        ("sendBytes(message.bytes)", "sendBytes(message)"),
        ("sendBytes(message.bytes)", "send(message.bytes)"),
        ("sendBytes(message.bytes)", 'sendBytes("text")'),
    ]:
        assert original.count(old) == 1
        feed.write_text(original.replace(old, new))
        proc = compile_app(src, sdk, src / "out", False)
        assert proc.returncode == 1 and "link\t" not in proc.stderr, (new, proc)
        assert not (src / "out/main.ll").exists()
    print("invalid WebSocket arity and frame types rejected before generation")


def verify(work, sdk):
    reject_arguments(work, sdk)
    runtime = sdk / "runtime"
    record = runtime / "naxus_digest.txt"
    sse = runtime / "naxus_sse.txt"
    original, events = record.read_bytes(), sse.read_bytes()
    obj = runtime / "platform.o"
    assert not obj.exists()
    try:
        for release in (False, True):
            for case in CASES:
                build(work / f"{case}-{release}", sdk, case, release)
            print("release" if release else "debug", "six stream plans, symbols, dependencies and exchanges OK")
        record.unlink()
        build(work / "unused", sdk, "sse", False)
        build(work / "missing", sdk, "text", False, error="invalid SDK runtime provider")
        for i, invalid in enumerate(("source ../escape", "source x|y", "option -lcrypto", "library crypto",
                                     "source naxus_digest_openssl\nlibrary -crypto")):
            record.write_text(invalid)
            build(work / f"bad-{i}", sdk, "text", False, error="invalid SDK runtime provider")
        subprocess.run(["/usr/bin/clang", "-fmodules", "-fobjc-arc", f"-fmodules-cache-path={work / 'modules'}",
                        "-I", runtime, "-c", HERE / "fixtures/http-response/digest-macos.m", "-o", obj], check=True)
        # Keep the original source present. Only the selected record changes.
        for release in (False, True):
            record.write_text("object platform\n")
            sse.write_bytes(events)
            # Re-link the unchanged application, including its original port.
            src = work / f"both-{release}"
            swapped = src / "swapped"
            proc = compile_app(src, sdk, swapped, release)
            assert proc.returncode == 0, proc
            inspect(swapped, proc.stderr, CASES["both"], True, False)
            for name in ("main.ll", "main.o"):
                assert (src / "out" / name).read_bytes() == (swapped / name).read_bytes()
            build(work / f"switch-{release}", sdk, "both", release, platform=True)
            # A separate SDK implementation can still require the library.
            sse.write_bytes(events + b"library crypto\n")
            build(work / f"retained-{release}", sdk, "both", release, platform=True, shared=True)
            record.write_bytes(original)
            build(work / f"dedup-{release}", sdk, "both", release, shared=True)
        print("same IR, object and digest contract, provider replacement, shared dependency, recovery and rejection OK")
    finally:
        record.write_bytes(original)
        sse.write_bytes(events)
        obj.unlink(missing_ok=True)
