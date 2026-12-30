"""Exercise debug exclusively through SDK JSON Lines. The fixture sends DOM events, never CDP."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from queue import Empty, Queue
import select
import shutil
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit

from js_browser import sample


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b''
        if self.path == '/next':
            try:
                body = self.server.commands.get_nowait()
            except Empty:
                pass
        else:
            self.server.observed.put(self.path)
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def events(work):
    with HTTPServer(('127.0.0.1', 0), Fixture) as fixture:
        fixture.commands, fixture.observed = Queue(), Queue()
        html = work / 'index.html'
        # The fixture belongs to the temporary HTML only. Report actual DOM
        # values after the handler returns, including when it paused mid-call.
        html.write_text(html.read_text() + """
<script>
addEventListener("load", async () => {
  const report = path => fetch("http://127.0.0.1:PORT/" + path);
  const input = document.querySelector("#query");
  const total = () => document.querySelector("#total").textContent;
  await report("load/" + total());
  while (true) {
    const action = await (await report("next")).text();
    if (action) {
      if (action === "clear") document.querySelector("#clear").click();
      else { input.value = action; input.dispatchEvent(new Event("input")); }
      await report("result/" + total());
    }
    await new Promise(resolve => setTimeout(resolve, 30));
  }
});
</script>""".replace('PORT', str(fixture.server_port)))
        worker = Thread(target=fixture.serve_forever, daemon=True)
        worker.start()
        try:
            yield fixture
        finally:
            fixture.shutdown()
            worker.join()


class Client:
    def __init__(self, proc):
        self.proc = proc
        self.seq = 0

    def read(self):
        assert select.select([self.proc.stdout], [], [], 12)[0], ('timeout', self.seq)
        line = self.proc.stdout.readline()
        assert line, self.proc.poll()
        return json.loads(line)

    def event(self, name):
        msg = self.read()
        assert msg['event'] == name, msg
        return msg

    def call(self, command, error=None, **params):
        self.seq += 1
        request = dict(id=self.seq, command=command, **params)
        self.proc.stdin.write((json.dumps(request) + '\n').encode())
        reply = self.read()
        assert reply['id'] == self.seq and reply['ok'] == (error is None), (request, reply)
        if error:
            assert reply['error'] == error, reply
        return reply

    def pause(self, name, line):
        event = self.event('paused')
        top = event['frame']
        assert top['function'] == name and top['source']['line'] == line, event
        return event['pauseId']

    def values(self, **params):
        rows = self.call('variables', **params)['variables']
        assert len({v['name'] for v in rows}) == len(rows)
        return {v['name']: v for v in rows}


def parity(cli, work, env, port, routing=False):
    outputs = []
    for profile, args in [('debug', []), ('release', ['--release'])]:
        subprocess.run([cli, 'build', *args], cwd=work, env=env, check=True, stdout=subprocess.PIPE, timeout=30)
        folder = work / 'out' / profile
        assert list(folder.glob('*.mjs')) == [folder / 'main.mjs']
        assert not list(folder.glob('*.map'))
        outputs.append((folder / 'main.mjs').read_bytes())
    conn = HTTPConnection('127.0.0.1', port, timeout=4)
    conn.request('GET', '/out/debug/main.mjs')
    response = conn.getresponse()
    assert response.getheader('SourceMap') == '/__naxus/1/main.mjs.map'
    js = response.read()
    conn.close()
    assert outputs[0] == outputs[1] == js
    if routing:
        # The router reserves the literal __naxus path segment.
        js = js.replace(b'["out", "__naxus"]', b"")
    for marker in (b'__naxus', b'Debugger.', b'sourceMappingURL', b'location.reload', b'x_naxus'):
        assert marker not in js


def exercise(cli, work, env, page, client):
    ready = client.event('ready')
    port = urlsplit(ready['url']).port
    assert ready['generation'] == 1
    assert page.observed.get(timeout=8) == '/load/70'
    parity(cli, work, env, port)
    call = client.call
    client.proc.stdin.write(b'{"id":0,"command":"quit"\n')
    assert client.read()['error'] == 'invalid-request'
    call('missing', error='unknown-command')
    call('pause')
    client.event('paused')
    call('pause', error='already-paused')
    call('continue')
    call('stack', error='not-paused')
    call('break', file='main.nx', line=3, error='unresolved-position')
    call('break', file='search.nx', line=5, column=999, error='unresolved-position')
    b = call('break', file='main.nx', line=10, column=50)['result']
    assert b['actual']['source'] == b['requested']
    assert b['actual']['generated']['columnNumber'] >= 2
    c = call('break', file='search.nx', line=5, column=14)['result']
    assert len(call('breakpoints')['breakpoints']) == 2
    page.commands.put('京'.encode())
    stop = client.pause('App.render', 10)
    assert client.values(pauseId=stop)['query']['value'] == '京'
    call('stepInto', pauseId=stop)
    client.pause('Search.sum', 2)
    call('variables', pauseId=stop, error='stale-pause')
    assert client.values()['query']['value'] == '京'
    call('stepOver')
    client.pause('Search.sum', 3)
    assert client.values()['total']['reason'] == 'uninitialized'
    call('continue')
    stop = client.pause('Search.sum', 5)
    stack = call('stack')['frames']
    assert [v['function'] for v in stack[:2]] == ['Search.sum', 'App.render']
    assert [v['source']['file'] for v in stack[:2]] == ['search.nx', 'main.nx']
    values = client.values()
    assert set(values) == {'query', 'total'}
    assert (values['query']['scope'], values['query']['value']) == ('parameter', '京')
    assert (values['total']['type'], values['total']['value']) == ('int', '10')
    caller = client.values(frame=1)['query']
    assert (caller['scope'], caller['value']) == ('local', '京')
    call('variables', frame=99, error='unmapped-frame')
    call('stepOver')
    event = client.event('paused')
    assert event['frame']['source']['file'] == 'search.nx'
    assert event['frame']['source'] != stack[0]['source'], event
    call('stepOut')
    client.pause('App.render', 10)
    for row in (b, c):
        call('clear', breakpoint=row['breakpoint'])
    call('continue')
    assert page.observed.get(timeout=8) == '/result/30'
    page.commands.put(b'clear')
    assert page.observed.get(timeout=8) == '/result/70'
    print('stepInto/Over/Out, stack, locals and DOM 70/30/70 passed', flush=True)

    search = work / 'search.nx'
    original = search.read_text()
    call('break', file='search.nx', line=5)
    search.write_text(original.replace('total + 20', 'total + "bad"'))
    client.event('buildFailed')
    assert call('status')['generation'] == 1
    page.commands.put('京'.encode())
    client.pause('Search.sum', 5)
    call('continue')
    assert page.observed.get(timeout=8) == '/result/30'
    search.write_text(original.replace('total + 20', 'total + 25'))
    loaded = client.event('ready')
    assert loaded['generation'] == 2 and loaded['breakpoints'][0]['actual'] is not None, loaded
    assert page.observed.get(timeout=8) == '/load/75'
    call('stack', generation=1, error='stale-generation')
    call('variables', pauseId=stop, error='stale-pause')
    page.commands.put('京'.encode())
    client.pause('Search.sum', 5)
    call('clear', breakpoint=loaded['breakpoints'][0]['breakpoint'])
    call('continue')
    assert page.observed.get(timeout=8) == '/result/35'
    print('failed build, reload and rebinding passed', flush=True)

    source = """class Search {
  sum(query: string): i64 {
    let total: i64 = 0;
    if ("東京".contains(query)) {
      let points: i64 = 9223372036854775807;
      total = total + points;
    }
    if ("京都".contains(query)) {
      let points: i64 = 1;
      total = total + points;
    }
    let label = "𠮷"; if ("大阪".contains(query)) { total = 0; }
    return total;
  }
}
"""
    search.write_bytes(source.replace('\n', '\r\n').encode())
    assert client.event('ready')['generation'] == 3
    assert page.observed.get(timeout=8) == '/load/0'
    for line in (6, 10):
        call('break', file='search.nx', line=line)
    col = len(source.splitlines()[11].split('contains')[0].encode('utf-16-le')) // 2 + 1
    call('break', file='search.nx', line=12, column=col)
    page.commands.put('京'.encode())
    for line, expected in [(6, '9223372036854775807'), (10, '1')]:
        client.pause('Search.sum', line)
        values = client.values()
        assert (values['points']['scope'], values['points']['type'], values['points']['value']) == ('block', 'i64', expected), values
        call('continue')
    client.pause('Search.sum', 12)
    values = client.values()
    assert 'points' not in values and values['total']['value'] == '-9223372036854775808', values
    assert values['label']['value'] == '𠮷'
    call('continue')
    assert page.observed.get(timeout=8) == '/result/-9223372036854775808'
    print('same-name blocks, int64 limits, CRLF and UTF-16 passed', flush=True)
    # Drop the old locations on a shorter program, retaining the requests.
    search.write_text("class Search { sum(query: string): int { return 8; } }")
    ready = client.event("ready")
    assert ready["generation"] == 4
    assert len(ready["breakpoints"]) == 3 and all(b["actual"] is None for b in ready["breakpoints"])
    assert page.observed.get(timeout=8) == "/load/8"
    call('quit')
    return port


def main(sdk):
    cli = sdk / 'bin/naxus'
    env = dict(os.environ, PATH='/usr/bin:/bin')
    assert not shutil.which('node', path=env['PATH'])
    with TemporaryDirectory() as tmp:
        work = Path(tmp) / 'app'
        sample(work)
        # A later reload replaces the int-returning service with an i64
        # service. Keep the DOM output lossless across both signatures.
        main = work / 'main.nx'
        before = 'setInt("total", this.search.sum(query))'
        assert main.read_text().count(before) == 1
        main.write_text(main.read_text().replace(before, 'setI64("total", i64(this.search.sum(query)))'))
        args = [cli, 'debug', '--stdio', '--headless']
        assert subprocess.run([cli, 'debug', '--invalid'], cwd=work, env=env).returncode == 2
        with events(work) as page, (work.parent / 'stderr').open('wb') as err:
            proc = subprocess.Popen(args, cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=err, env=env, bufsize=0)
            try:
                port = exercise(cli, work, env, page, Client(proc))
                assert proc.wait(timeout=8) == 0 and not proc.stdout.read()
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=8)
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(('127.0.0.1', port))
        print('JSON Lines, parity, isolation and port release passed')
        # A closed CDP pipe must not keep the server alive.
        bad = subprocess.run(args, cwd=work, env=dict(env, CHROME='/usr/bin/false'),
                             capture_output=True, timeout=12)
        assert bad.returncode == 1 and json.loads(bad.stdout)['error'] == 'startup', bad
        with subprocess.Popen(args, cwd=work, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, bufsize=0) as proc:
            try:
                Client(proc).event('ready')
                proc.stdin.close()
                assert proc.wait(timeout=8) == 0
            finally:
                if proc.poll() is None:
                    proc.terminate()
        # Capture only the PID and profile of the Chrome launched by this test.
        launcher = work.parent / 'chrome'
        launcher.write_text("""#!/bin/sh
printf '%s\\n' "$$" "$1" > "$CHILD_INFO"
exec "$TEST_CHROME" "$@"
""")
        launcher.chmod(0o700)
        info = work.parent / 'child'
        chrome = env.get('CHROME') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
        child_env = dict(env, CHROME=str(launcher), CHILD_INFO=str(info), TEST_CHROME=chrome)
        for extra in ([], ["--components"], ["--trace-state"]):
            with subprocess.Popen(args + extra, cwd=work, env=child_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, bufsize=0) as proc:
                try:
                    client = Client(proc)
                    ready = client.event('ready')
                    if extra:
                        state = client.call("components")
                        assert state["complete"] and not state["components"], state
                    pid, arg = info.read_text().splitlines()
                    assert arg.startswith('--user-data-dir=/private/tmp/naxus-chrome-')
                    profile = Path(arg.split('=', 1)[1])
                    assert profile.is_dir() and int(pid) > 1
                    os.kill(int(pid), signal.SIGTERM)
                    client.event('disconnected')
                    assert proc.wait(timeout=8) == 1
                    assert not profile.exists()
                    with socket.socket() as sock:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        sock.bind(('127.0.0.1', urlsplit(ready['url']).port))
                finally:
                    if proc.poll() is None:
                        proc.terminate()
        print('Chrome startup failure, disconnect, profile cleanup and stdin EOF passed')


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve())
