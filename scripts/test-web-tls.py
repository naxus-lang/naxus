"""Optional server-side TLS, including WebSocket and pipelined chunked input."""
from pathlib import Path
import runpy
from shutil import copytree
import socket
import ssl
import subprocess
import sys
import tempfile
import time

web = runpy.run_path('scripts/test-web.py')


def test(app, cert):
    ctx = ssl.create_default_context(cafile=str(cert))
    server = subprocess.Popen([app])
    try:
        for _ in range(250):
            assert server.poll() is None
            try:
                socket.create_connection(('127.0.0.1', 19084), 2).close()
                break
            except ConnectionRefusedError:
                time.sleep(.02)
        # A stalled ClientHello must not block the single worker.
        with web['connect']() as stalled:
            stalled.sendall(b'\x16\x03')
            with web['connect']() as raw, ctx.wrap_socket(raw, server_hostname='localhost') as s:
                with s.makefile('rb') as f:
                    s.sendall(b'POST /api/echo HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n'
                              b'3\r\nabc\r\n0\r\n\r\nGET /api/health HTTP/1.1\r\nHost: localhost\r\n\r\n')
                    for expected in [b'abc', b'ok']:
                        status, h = web['headers'](f)
                        assert status == 200 and f.read(int(h['Content-Length'])) == expected
                assert s.version() in ('TLSv1.2', 'TLSv1.3')
        with web['connect']() as raw, ctx.wrap_socket(raw, server_hostname='localhost') as s:
            with s.makefile('rb') as f:
                web['ws'](s, f)
                s.sendall(web['frame'](129, b'tls'))
                assert f.read(5) == b'\x81\x03tls'
        with web['connect']() as raw, ctx.wrap_socket(raw, server_hostname='localhost') as s:
            with s.makefile('rb') as f:
                web['ws'](s, f, b'/feed/binary')
                s.sendall(web['frame'](130, b'\x00\xff'))
                assert f.read(4) == b'\x82\x02\x00\xff'
        with web['connect']() as raw:
            try:
                ctx.wrap_socket(raw, server_hostname='other.invalid').close()
                raise AssertionError('wrong hostname accepted')
            except ssl.SSLCertVerificationError:
                pass
        with web['connect']() as raw, ctx.wrap_socket(raw, server_hostname='localhost') as s:
            s.sendall(b'GET /feed/events HTTP/1.1\r\nHost: localhost\r\n\r\n')
            with s.makefile('rb') as f:
                assert web['headers'](f)[0] == 200
                assert f.readline() == b'data: connected\n'
            server.terminate()
            assert server.wait(timeout=5) == 0
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()


def prepare(root, cert, key):
    for folder in ('packages', 'stdlib', 'examples/web'):
        copytree(folder, root/folder)
    config = root/'examples/web/http-config.nx'
    config.write_text(f"""import {{ HttpOptions }} from 'packages/naxus-http/http-options';
import {{ HttpsOptions }} from 'packages/naxus-http/https-options';
class HttpConfig {{
  constructor(private http: HttpOptions, private https: HttpsOptions) {{}}
  configure(): void {{
    this.http.bind("127.0.0.1");
    this.http.limits(1, 32, 8, 3000);
    this.https.tls("{cert}", "{key}");
  }}
}}
""")
    return root/'examples/web/main.nx'


def verify(app, cert, key):
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost',
                    '-keyout', key, '-out', cert], check=True, stderr=subprocess.DEVNULL)
    test(app, cert)
    key.rename(key.with_name('unavailable.pem'))
    assert subprocess.run([app], timeout=3).returncode != 0
    print("TLS, chunked keep-alive, WSS, SSE, bad hostname and missing key OK")


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        app, cert, key = root/'server', root/'cert.pem', root/'key.pem'
        entry = prepare(root, cert, key)
        subprocess.run([sys.executable, '-B', 'scripts/build-web.py', entry, '-o', app,
                        *sys.argv[1:]], check=True)
        verify(app, cert, key)
