"""HTTP/1.1 integration tests against the compiled Naxus example."""
import concurrent.futures
import contextlib
import http.client
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import socket
import struct
import subprocess
import sys
import time


PORT = 19084


def connect(address='127.0.0.1'):
    return socket.create_connection((address, PORT), timeout=4)


def exchange(i):
    c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=5)
    try:
        c.request("GET", "/api/health")
        assert c.getresponse().read() == b'ok'
        sock = c.sock
        for k in range(3):
            body = str(i * 100 + k).encode() * 1000
            c.request('POST', '/api/echo', body)
            r = c.getresponse()
            assert r.status == 200 and r.read() == body
            assert c.sock is sock and sock
    finally:
        c.close()


def headers(stream):
    status = int(stream.readline().split()[1])
    return status, http.client.parse_headers(stream)


def ws(s, stream, path=b'/feed/echo'):
    s.sendall(b'GET ' + path + b' HTTP/1.1\r\nHost: localhost\r\n'
              b'Connection: Upgrade\r\nUpgrade: websocket\r\n'
              b'Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n')
    status, h = headers(stream)
    assert status == 101 and h['Sec-WebSocket-Accept'] == 's3pPLMBiTxaQ9kYGzzhZRbK+xOo='


def frame(op, data):
    mask = b'abcd'
    n = len(data)
    size = bytes([128 | n]) if n < 126 else (struct.pack('!BH', 254, n) if n <= 65535
                                             else struct.pack('!BQ', 255, n))
    return bytes([op]) + size + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data))


def mixed_batches():
    # Four workers can each have >40 ready peers. Alternate dense bursts,
    # suspended requests, buffered input and idle peers without a timing SLA.
    with contextlib.ExitStack() as stack:
        peers = []
        for _ in range(192):
            conn = stack.enter_context(connect())
            peers.append((conn, stack.enter_context(conn.makefile('rb'))))
        for turn in range(12):
            expected = []
            pending = []
            for i, (conn, stream) in enumerate(peers):
                if turn == 7 and i % 3 == 0:
                    continue
                if turn == 8 and i % 24 == 0:
                    # Suspend a partial read and grow the receive buffer beyond
                    # the retention limit. Reuse this connection on later turns.
                    body = bytes([65 + i // 24]) * 24576
                    conn.sendall(b'POST /api/echo HTTP/1.1\r\nHost: localhost\r\n'
                                 b'Content-Length: 24576\r\n\r\n' + body[:16])
                    pending.append((conn, body[16:]))
                    expected.append((stream, body))
                    continue
                path = b'wait' if 4 <= turn < 6 and (i + turn) % 8 == 0 else b'health'
                count = 2 if turn == 6 and i % 4 == 0 else 1
                conn.sendall((b'GET /api/' + path + b' HTTP/1.1\r\nHost: localhost\r\n\r\n') * count)
                expected.extend([(stream, b'ok')] * count)
            for conn, rest in pending:
                conn.sendall(rest)
            for stream, body in expected:
                status, h = headers(stream)
                assert status == 200 and h['Content-Length'] == str(len(body))
                assert stream.read(len(body)) == body


def run():
    mixed_batches()
    with connect() as s, s.makefile('rb') as f:
        s.sendall(b'GET /feed/events HTTP/1.1\r\nHost: localhost\r\n\r\n')
        status, h = headers(f)
        assert status == 200 and h['Content-Type'] == 'text/event-stream'
        assert f.readline() == b'data: connected\n' and f.readline() == b'\n'
        assert f.readline() == b'data: tick\n'
    with connect() as s, s.makefile('rb') as f:
        ws(s, f)
        s.sendall(frame(1, b'hel') + frame(137, b'!') + frame(128, b'lo'))
        assert f.read(10) == b'\x8a\x01!\x81\x05hello'
        s.sendall(frame(130, b'\x00\xff'))
        assert f.read(4) == b'\x82\x02\x00\xff'
        s.sendall(frame(136, struct.pack('!H', 1000)))
        assert f.read(4) == b'\x88\x02\x03\xe8'
    with connect() as s, s.makefile('rb') as f:
        ws(s, f)
        s.sendall(b'\x81\x00')
        assert f.read(4) == b'\x88\x02\x03\xea'
    with connect() as s, s.makefile('rb') as f:
        ws(s, f, b'/feed/binary')
        data = bytes(range(256)) * 256
        s.sendall(frame(2, data[:256]) + frame(137, b'?') + frame(128, data[256:]))
        assert f.read(3) == b'\x8a\x01?'
        assert f.read(10) == b'\x82\x7f' + struct.pack('!Q', len(data))
        assert f.read(len(data)) == data
        s.sendall(frame(130, b'') + frame(130, data) + frame(129, b'text'))
        assert f.read(2) == b'\x82\x00'
        assert f.read(10) == b'\x82\x7f' + struct.pack('!Q', len(data))
        assert f.read(len(data)) == data
        assert f.read(4) == b'\x88\x02\x03\xeb'
    with connect() as s, s.makefile('rb') as f:
        ws(s, f, b'/feed/binary')
        # The advertised length is sufficient to reject the message.
        s.sendall(b'\x82\xff' + struct.pack('!Q', 1024 * 1024 + 1) + b'abcd')
        assert f.read(4) == b'\x88\x02\x03\xf1'
    for bad in [b'Content-Length: 0\r\nContent-Length: 1', b'Content-Length: -1',
                b'Transfer-Encoding: chunked\r\nContent-Length: 0',
                b'Content-Length: 0\r\nTransfer-Encoding: chunked',
                b'Transfer-Encoding: chunked, chunked', b'Content-Length: 10x']:
        with connect() as s, s.makefile('rb') as f:
            s.sendall(b'POST /api/echo HTTP/1.1\r\nHost: localhost\r\n' + bad + b'\r\n\r\n')
            assert headers(f)[0] == 400
    with connect() as s, s.makefile('rb') as f:
        s.sendall(b'POST /api/echo HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: Chunked\r\n\r\n'
                  b'3;kind="a;b"\r\nabc\r\n1000\r\n' + b'x'*4096 + b'\r\n0\r\nX-Trace: 1\r\n\r\n'
                  b'GET /api/health HTTP/1.1\r\nHost: x\r\n\r\n')
        status, h = headers(f)
        assert status == 200 and f.read(int(h['Content-Length'])) == b'abc'+b'x'*4096
        assert headers(f)[0] == 200 and f.read(2) == b'ok'
    for body, code in [(b'0\r\nHost: x\r\n\r\n', 400), (b'100001\r\n', 413),
                       (b'1\r\nx..', 400), (b'-1\r\n', 400), (b'1;=bad\r\n', 400)]:
        with connect() as s, s.makefile('rb') as f:
            s.sendall(b'POST /api/echo HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n'+body)
            assert headers(f)[0] == code
    for last in [b'', b'Last-Event-ID: 1\r\n']:
        with connect() as s, s.makefile('rb') as f:
            s.sendall(b'GET /feed/updates HTTP/1.1\r\nHost: localhost\r\n' + last + b'\r\n')
            assert headers(f)[0] == 200
            greeting = b'id: 1\nevent: ready\nretry: 2000\ndata: connected\n\n'
            assert f.read() == (b'' if last else greeting) + b'data: one\n\ndata: two\n\n'
    with connect() as slow:
        slow.sendall(b'GET /api/health HTTP/1.1\r\nHo')
        with concurrent.futures.ThreadPoolExecutor(48) as ex:
            list(ex.map(exchange, range(96)))
    for _ in range(24):
        with connect() as s:
            s.sendall(b'POST /api/echo HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n\r\nabc')
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
    exchange(200)
    print("HTTP concurrent/keep-alive/DI, SSE, WS, bad frames, disconnect OK")


def limits():
    with contextlib.ExitStack() as stack:
        for _ in range(2):
            conn = stack.enter_context(connect())
            ws(conn, stack.enter_context(conn.makefile('rb')))
        with connect() as s, s.makefile('rb') as f:
            s.sendall(b'GET /api/health HTTP/1.1\r\nHost: localhost\r\n\r\n')
            assert headers(f)[0] == 503
    with connect() as s, s.makefile('rb') as f:
        s.sendall(b'POST /api/echo HTTP/1.1\r\nHost: x\r\nContent-Length: 10\r\n\r\na')
        assert headers(f)[0] == 503
    with connect() as s, s.makefile('rb') as f:
        ws(s, f, b'/feed/binary')
        s.sendall(frame(130, b'a'))
        assert f.read(4) == b'\x88\x02\x03\xef'
    exchange(321)
    print('HTTP concurrency cap, partial body timeout and recovery OK')


def ipv6():
    with connect('::1') as client, client.makefile('rb') as stream:
        client.sendall(b'GET /api/health HTTP/1.1\r\nHost: [::1]\r\n\r\n')
        assert headers(stream)[0] == 200


def launch(binary, check, address='127.0.0.1', port=19084):
    global PORT
    PORT = port
    p = subprocess.Popen([binary])
    try:
        for _ in range(500):
            try:
                connect(address).close()
                break
            except OSError:
                time.sleep(.02)
        else:
            raise RuntimeError(f"server failed to start, exit={p.poll()}")
        assert p.poll() is None
        check()
        with connect(address) as s, s.makefile('rb') as f:
            ws(s, f)
            p.terminate()
            assert p.wait(timeout=5) == 0
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


if __name__ == '__main__':
    launch(sys.argv[1], run)
    if '--limits' in sys.argv:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in ('packages', 'examples/web'):
                copytree(folder, root/folder)
            config = root/'examples/web/http-config.nx'
            feed = root/'examples/web/feed-controller.nx'
            feed.write_text(feed.read_text().replace('await socket.sendBytes(message.bytes);',
                            'let invalid = new List<int>{}; invalid.add(256); await socket.sendBytes(invalid);'))
            base = config.read_text().replace('4, 4096, 512, 30000', '1, 16, 2, 250')
            for address, check in [('127.0.0.1', limits), ('::1', ipv6), ('not-an-address', None)]:
                config.write_text(base.replace('this.http.limits(',
                                  f'this.http.bind("{address}"); this.http.limits('))
                subprocess.run([sys.executable, '-B', 'scripts/build-web.py', root/'examples/web/main.nx',
                                '-o', root/'server'], check=True)
                if check:
                    launch(root/'server', check, address)
                else:
                    assert subprocess.run([root/'server'], timeout=3).returncode != 0
            print('IPv6 loopback and invalid bind OK')
