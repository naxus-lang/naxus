"""Only run against a fresh, private, Unix-socket-only cluster."""
import concurrent.futures
import contextlib
import http.client
import json
import os
from pathlib import Path
from shutil import copytree
import socket
import struct
import subprocess
import sys
import tempfile
import time


@contextlib.contextmanager
def cluster(port=5432):
    pg = Path(subprocess.check_output(['pg_config', '--bindir'], text=True).strip())
    with tempfile.TemporaryDirectory() as sock:
        data = Path(sock) / 'data'
        subprocess.run([pg/'initdb', '-D', data, '-U', 'postgres', '--no-sync', '--locale=C',
                        '-E', 'UTF8', '-A', 'trust'], check=True, stdout=subprocess.DEVNULL)
        with (data/'postgresql.conf').open('a') as f:
            f.write(f"\nport = {port}\nlisten_addresses = ''\nunix_socket_directories = '{sock}'\n")
        control = [pg/'pg_ctl', '-D', data, '-w']
        subprocess.run([*control, '-l', Path(sock)/'server.log', 'start'], check=True)
        try:
            env = {k: v for k, v in os.environ.items() if not k.startswith('PG')}
            env.update(PGHOST=sock, PGDATABASE='postgres', PGUSER='postgres', PGPORT=str(port))
            def sql(statement):
                return subprocess.check_output([pg/'psql', '-XAt', '-v', 'ON_ERROR_STOP=1',
                                                '-c', statement], env=env, text=True).strip()
            yield env, sql
        finally:
            subprocess.run([*control, '-m', 'immediate', 'stop'], check=True)


def request(body=None, *, port=19085):
    c = http.client.HTTPConnection('127.0.0.1', port, timeout=6)
    try:
        if body is None:
            c.request('GET', '/db/probe')
        else:
            c.request('POST', '/db/pair', body)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def eventually(check):
    for _ in range(100):
        if check():
            return
        time.sleep(.02)
    raise AssertionError('condition not met within deadline')


def test(exe, port=19085, db_port=5432):
    def send(body=None):
        return request(body, port=port)

    with cluster(db_port) as (env, sql):
        sql('CREATE TABLE m24 (value text, pid int)')
        sessions = " FROM pg_stat_activity WHERE application_name='naxus_m24'"
        server = subprocess.Popen([exe], env=env)
        try:
            for _ in range(100):
                assert server.poll() is None, server.returncode
                try:
                    assert send() == (200, b'ok')
                    break
                except ConnectionRefusedError:
                    time.sleep(.02)
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            c.request('GET', '/db/session')
            assert c.getresponse().read() == b'ok'
            assert sql('SELECT count(*)'+sessions) == '1'
            c.request('GET', '/db/rows')
            r = c.getresponse()
            assert r.status == 200 and json.loads(r.read()) == [{'id': 42}]
            c.close()
            with concurrent.futures.ThreadPoolExecutor(8) as ex:
                results = list(ex.map(send, map(str, range(48))))
            assert results == [(200, b'ok')]*48, results
            assert sql("SELECT count(*) FROM (SELECT value FROM m24 GROUP BY value "
                       "HAVING count(*)=2 AND count(DISTINCT pid)=1) x") == '48'
            assert sql("SELECT count(*)"+sessions) == '2'
            assert send('reject')[0] == 500
            with contextlib.ExitStack() as stack:
                for _ in range(2):
                    s = stack.enter_context(socket.create_connection(('127.0.0.1', port)))
                    s.sendall(b'POST /db/pair HTTP/1.1\r\nHost: localhost\r\nContent-Length: 4\r\n\r\nslow')
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                eventually(lambda: sql("SELECT count(*)"+sessions+" AND state='active' AND query LIKE '%pg_sleep%'") == '2')
                with concurrent.futures.ThreadPoolExecutor(12) as ex:
                    assert [r[0] for r in ex.map(send, [None]*12)] == [503]*12
            eventually(lambda: sql('SELECT count(*)'+sessions+" AND state!='idle'") == '0')
            assert sql("SELECT count(*) FROM m24") == "96", sql("SELECT value,count(*) FROM m24 GROUP BY value HAVING value IN ('slow','reject')")
            assert send() == (200, b'ok')
            server.terminate()
            assert server.wait(timeout=5) == 0
            eventually(lambda: sql('SELECT count(*)'+sessions) == '0')
            print('pool, pinning, rollback, overload, cancellation, recovery and shutdown OK')
        finally:
            if server.poll() is None:
                server.kill()
                server.wait()


if __name__ == '__main__':
    test(sys.argv[1])
    if '--multi' in sys.argv:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder in ('packages', 'examples/web-pg'):
                copytree(folder, root/folder)
            config = root/'examples/web-pg/http-config.nx'
            base = config.read_text()
            assert 'this.http.limits(1,' in base
            config.write_text(base.replace('this.http.limits(1,', 'this.http.limits(4,'))
            subprocess.run([sys.executable, '-B', 'scripts/build-web.py', config.parent/'main.nx',
                            '-o', root/'server'], check=True)
            test(root/'server')
