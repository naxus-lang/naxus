"""Exercise naxus debug with one persistent Chrome tab, no external HTTP server or Node."""
import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import select
import shutil
import socket
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
import time

from js_browser import sample


def until(probe, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = probe()
        if value:
            return value
        time.sleep(.025)
    raise AssertionError(f'timeout waiting for {probe}')


@contextmanager
def tab(exe, profile, url, *, commands=False, on_event=None):
    # Chrome's remote debugging pipe uses descriptors 3 and 4, with NUL framing.
    r, send = os.pipe()
    receive, w = os.pipe()
    def connect():
        os.dup2(r, 3, inheritable=True)
        os.dup2(w, 4, inheritable=True)
        os.set_inheritable(3, True)
        os.set_inheritable(4, True)
    args = [exe, '--headless', '--disable-background-networking', '--disable-sync', '--no-first-run',
            '--remote-debugging-pipe', '--user-data-dir=' + str(profile), 'about:blank']
    chrome = subprocess.Popen(args, preexec_fn=connect, close_fds=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.close(r)
    os.close(w)
    buf = b''
    seq = 0

    def call(method, session=None, **params):
        nonlocal buf, seq
        seq += 1
        msg = dict(id=seq, method=method, params=params)
        if session:
            msg['sessionId'] = session
        os.write(send, json.dumps(msg).encode() + b'\0')
        while True:
            while b'\0' not in buf:
                assert select.select([receive], [], [], 10)[0], method
                chunk = os.read(receive, 65536)
                assert chunk, chrome.poll()
                buf += chunk
            event, buf = buf.split(b'\0', 1)
            obj = json.loads(event)
            if on_event and 'method' in obj:
                on_event(obj)
            if obj.get('id') == seq:
                return obj

    try:
        target = call('Target.createTarget', url='about:blank')['result']['targetId']
        session = call('Target.attachToTarget', targetId=target, flatten=True)['result']['sessionId']
        call('Page.enable', session)
        call('Page.addScriptToEvaluateOnNewDocument', session, source="""
          sessionStorage.loads = Number(sessionStorage.loads || 0) + 1;
          window.addEventListener('DOMContentLoaded', () => {
            const total = document.querySelector('#total');
            if (total) {
              window.writes = new MutationObserver(() => {});
              writes.observe(total, {childList:true});
            }
          });
        """)
        call('Page.navigate', session, url=url)

        def evaluate(expr):
            msg = call('Runtime.evaluate', session, expression=expr, returnByValue=True)
            if 'error' in msg and 'context' in msg['error']['message'].lower():
                return None
            result = msg['result']
            assert 'exceptionDetails' not in result, result
            return result['result'].get('value')

        if commands:
            yield evaluate, lambda method, **params: call(method, session, **params)
        else:
            yield evaluate
    finally:
        os.close(send)
        os.close(receive)
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome.terminate()
            chrome.wait(timeout=5)


def decode(mapping, names=None, named=None):
    name = 0
    alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'
    source = line = column = 0
    points = {}
    for row, text in enumerate(mapping.split(';')):
        generated = 0
        if not text:
            continue
        for segment in text.split(','):
            numbers = []
            shift = value = 0
            for char in segment:
                n = alphabet.index(char)
                value |= (n & 31) << shift
                shift += 5
                if not n & 32:
                    numbers.append(-(value >> 1) if value & 1 else value >> 1)
                    shift = value = 0
            assert shift == 0 and len(numbers) in (4, 5)
            if len(numbers) == 5:
                name += numbers[4]
                if names is not None:
                    assert 0 <= name < len(names)
            generated += numbers[0]
            source += numbers[1]
            line += numbers[2]
            column += numbers[3]
            points[row, generated] = source, line, column
            if named is not None and len(numbers) == 5:
                named[row, generated] = name
    return points


def check_map(js, data, root):
    assert data['version'] == 3 and data['file'] == 'main.mjs'
    assert set(data['sources']) == {'main.nx', 'search.nx'}
    for path, text in zip(data['sources'], data['sourcesContent']):
        assert text.encode() == (root / path).read_bytes()
    named = {}
    points = decode(data['mappings'], data['names'], named)
    assert {'App.render', 'Search.sum', 'query', 'total'} <= {data['names'][i] for i in named.values()}
    for point, slot in zip(points, data['x_naxus']['slots']):
        if point in named:
            assert data['x_naxus']['symbols'][named[point]]['slot'] == slot
    assert {'App.render', 'Search.sum', 'query', 'total'} <= set(data['names'])
    assert len(points) == len(data['x_naxus']['slots'])
    lines = js.decode().splitlines()
    for generated, source, token in [('nxSetText("term",', 'main.nx', 'setText'),
                                      ('nxOnInput("query",', 'main.nx', 'onInput'),
                                      ('"京都".includes(', 'search.nx', 'contains')]:
        row, line = next((i, s) for i, s in enumerate(lines) if generated in s)
        col = len(line) - len(line.lstrip())
        f, original, offset = points[row, col]
        assert data['sources'][f] == source
        wanted = next((i, s) for i, s in enumerate(data['sourcesContent'][f].splitlines())
                      if token in s and (token != 'contains' or '京都' in s))
        prefix = wanted[1].split(token)[0]
        assert (original, offset) == (wanted[0], len(prefix.encode('utf-16-le')) // 2), (generated, original, offset, wanted)
    assert (0, 0) not in points


def verify(sdk, chrome, tmp):
    work = tmp / 'app'
    sample(work)
    env = dict(os.environ, PATH='/usr/bin:/bin')
    assert not shutil.which('node', path=env['PATH'])
    cli = sdk / 'bin/naxus'
    args = [cli, 'debug', '--port', '0']
    search = work / 'search.nx'
    entry = work / 'main.nx'
    html = work / 'index.html'
    for invalid in ('-1', '65536', 'not-a-port'):
        assert subprocess.run([cli, 'debug', '--port', invalid], cwd=work, env=env, timeout=5).returncode == 2
    initial = search.read_text()
    log = tmp / 'log'
    with log.open('w') as f:
        server = subprocess.Popen(args, cwd=work, env=env, stdout=f, stderr=subprocess.STDOUT)
    try:
        until(lambda: 'Reload 1' in log.read_text())
        url = log.read_text().splitlines()[0]
        port = int(url.rsplit(':', 1)[1].strip('/'))

        def get(path, status=200):
            c = HTTPConnection('127.0.0.1', port, timeout=3)
            c.request('GET', path)
            r = c.getresponse()
            body = r.read()
            c.close()
            assert r.status == status and r.getheader('Cache-Control') == 'no-store', (path, r.status)
            return r.getheader('SourceMap'), body

        def version():
            return int(get('/__naxus/version')[1])

        def compare():
            for flags in [[], ['--release']]:
                subprocess.run([cli, 'build', *flags], cwd=work, env=env, check=True, stdout=subprocess.PIPE)
            debug, release = (work / 'out' / p for p in ('debug', 'release'))
            for folder in (debug, release):
                assert list(folder.glob('*.mjs')) == [folder / 'main.mjs']
                assert not list(folder.glob('*.map'))
            url, js = get('/out/debug/main.mjs')
            assert js == (debug / 'main.mjs').read_bytes() == (release / 'main.mjs').read_bytes()
            for marker in (b'sourceMappingURL', b'__naxus', b'location.reload', str(tmp).encode()):
                assert marker not in js
            assert url and url.startswith('/__naxus/')
            extra, raw = get(url)
            assert not extra and str(tmp).encode() not in raw
            check_map(js, json.loads(raw), work)
            return js, url, raw

        c = HTTPConnection('127.0.0.1', port, timeout=3)
        c.request('GET', '/', headers={'Host': 'unrelated.invalid'})
        assert c.getresponse().status == 404
        c.close()
        original, map_url, raw = compare()
        for path in ['/main.nx', '/search.nx', '/naxus.toml', '/out/release/main.mjs',
                     '/out/debug/.main.mjs.naxus-sha256', '/../main.nx', '/%2e%2e/main.nx']:
            get(path, 404)
        assert not get('/')[0] and b'__naxus' not in html.read_bytes()
        with tab(chrome, tmp / 'profile', url) as evaluate:
            def check(n, total, filtered):
                read = 'document.readyState==="complete" && window.writes && [Number(sessionStorage.loads), Number(document.querySelector("#total").textContent)]'
                until(lambda: evaluate(read) == [n, total])
                result = evaluate("""(() => {
                  const input = document.querySelector('#query');
                  input.value = '京';
                  input.dispatchEvent(new Event('input', {bubbles:true}));
                  const values = [Number(document.querySelector('#total').textContent), writes.takeRecords().length];
                  document.querySelector('#clear').click();
                  return values.concat(Number(document.querySelector('#total').textContent), writes.takeRecords().length, input.value);
                })()""")
                assert result == [filtered, 1, total, 1, ''], result
                assert version() == n
                print('same tab', n, total, filtered, total, flush=True)

            check(1, 70, 30)
            before = time.monotonic()
            changed = initial.replace('total + 20', 'total + 25')
            search.write_text(changed)
            check(2, 75, 35)
            print('save to DOM + event checks ms', round((time.monotonic() - before) * 1000, 1))
            assert get(map_url)[1] == raw
            assert compare()[0] != original
            main = entry.read_text().replace('this.search.sum(query)', 'this.search.sum(query) + 1')
            entry.write_text(main)
            check(3, 76, 36)
            js, current, good = compare()
            search.write_text(changed.replace('total + 25', 'total + "bad"'))
            until(lambda: 'operand type mismatch' in log.read_text())
            assert 'search.nx\n5\n' in log.read_text()
            assert get('/out/debug/main.mjs') == (current, js) and get(current)[1] == good
            check(3, 76, 36)
            for points in [21, 22, 23, 24, 25]:
                search.write_text(initial.replace('total + 20', 'total + ' + str(points)))
            check(4, 76, 36)
            entry.write_text(('\n' + main).replace('\n', '\r\n'))
            check(5, 76, 36)
            assert compare()[0] == js
            search.write_text(changed.replace('    if ("京都"', '    let label = "𠮷"; if ("京都"'))
            check(6, 76, 36)
            compare()
            html.write_text(html.read_text().replace('<title>', '<title>Updated '))
            check(7, 76, 36)
            assert evaluate('document.title.startsWith("Updated ")')
            # New dependency, removal of the old one, and graph refresh.
            other = work / 'other.nx'
            other.write_text(initial.replace('class Search', 'class Other'))
            entry.write_text(main.replace('Search', 'Other').replace('./search.nx', './other.nx'))
            check(8, 71, 31)
            search.write_text(initial)
            time.sleep(.5)
            check(8, 71, 31)
            other.write_text(changed.replace('class Search', 'class Other'))
            check(9, 76, 36)
            manifest = work / 'naxus.toml'
            manifest.write_text(manifest.read_text().replace('0.1.0', '0.1.1'))
            check(10, 76, 36)
            time.sleep(.6)
            check(10, 76, 36)
            # Establish a separate browser feedback baseline. Each measurement
            # ends when the new DOM is observable. No timing threshold is used.
            delays = []
            for n in range(11, 20):
                points = n + 20
                source = initial.replace('class Search', 'class Other').replace('total + 20', f'total + {points}')
                started = time.monotonic()
                other.write_text(source)
                until(lambda: evaluate('document.querySelector("#total")?.textContent') == str(51 + points))
                delays.append(round((time.monotonic() - started) * 1000, 1))
                check(n, 51 + points, 11 + points)
            print('Save to DOM ms', delays, 'median', median(delays), flush=True)
            # The single-string fast path bypasses normal method lowering.
            previous = entry.read_bytes()
            entry.write_text('class App { run() { return "Hello"; } }')
            until(lambda: version() == 20)
            url, _ = get('/out/debug/main.mjs')
            data = json.loads(get(url)[1])
            point = decode(data['mappings'])[1, 2]
            assert point == (0, 0, entry.read_text().index('return')), point
        print('Chrome reload, maps, error recovery, parity and isolation passed')
    except BaseException:
        print(log.read_text()[-1200:])
        raise
    finally:
        server.terminate()
        server.wait(timeout=5)
    assert server.returncode == 0
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(('127.0.0.1', port))

    # Start with an unresolved import. The first successful build must wake
    # the waiting page, and a state initializer must not shift the map.
    entry.write_bytes(previous)
    other.unlink()
    with log.open('w') as f:
        server = subprocess.Popen(args, cwd=work, env=env, stdout=f, stderr=subprocess.STDOUT)
    try:
        until(lambda: 'Build failed' in log.read_text())
        url = log.read_text().splitlines()[0]
        port = int(url.rsplit(':', 1)[1].strip('/'))
        assert version() == 0
        get('/out/debug/main.mjs', 404)
        with tab(chrome, tmp / 'recovery', url) as evaluate:
            until(lambda: evaluate('document.body?.textContent.includes("Waiting for a successful build")'))
            other.write_text(initial.replace('class Search {', 'class Other { private calls: int;')
                             .replace('let total = 0;', 'this.calls = this.calls + 1; let total = 0;'))
            until(lambda: evaluate('document.querySelector("#total")?.textContent') == '71')
            assert evaluate('Number(sessionStorage.loads)') == 2
            map_url, js = get('/out/debug/main.mjs')
            assert js.startswith(b'let '), js[:60]
            data = json.loads(get(map_url)[1])
            call = 'nxSetText("term",'
            row, text = next((i, t) for i, t in enumerate(js.decode().splitlines()) if call in t)
            file, line, col = decode(data['mappings'])[row, text.index(call)]
            assert data['sources'][file] == 'main.nx'
            assert data['sourcesContent'][file].splitlines()[line][col:].startswith('setText')
        print('initial failure, new dependency, static state and automatic recovery passed')
    finally:
        server.terminate()
        server.wait(timeout=5)


def save_during_build(sdk, tmp):
    # Pause the compiler's completion after it has emitted its result. This
    # avoids relying on the size of the application to race an editor save.
    work = tmp / 'edits'
    sample(work)
    search = work / 'search.nx'
    initial = search.read_text()
    wrapper = tmp / 'wrapper/bin'
    wrapper.mkdir(parents=True)
    (wrapper.parent / "lib").symlink_to(sdk / "lib", target_is_directory=True)
    compiler = wrapper / 'naxus-compiler'
    compiler.write_text('''#!/bin/sh
export NAXUS_SDK="$REAL_SDK"
"$REAL_SDK/bin/naxus-compiler" "$@" || exit 1
if test -f pause; then
    touch ready
    while test -f pause; do sleep 0.02; done
fi
''')
    compiler.chmod(0o700)
    env = dict(os.environ, PATH='/usr/bin:/bin', REAL_SDK=str(sdk), NAXUS_SDK=str(wrapper.parent))
    log = tmp / 'inflight.log'
    pause = work / 'pause'
    with log.open('w') as f:
        server = subprocess.Popen([sdk / 'bin/naxus-dev', 'debug', '--port', '0'], cwd=work,
                                  stdout=f, stderr=subprocess.STDOUT, env=env)
    try:
        until(lambda: 'Reload 1' in log.read_text())
        port = int(log.read_text().splitlines()[0].rsplit(':', 1)[1].strip('/'))
        pause.touch()
        search.write_text(initial.replace('total + 20', 'total + 23'))
        until((work / 'ready').exists)
        search.write_text(initial.replace('total + 20', 'total + 27'))
        pause.unlink()
        until(lambda: 'Reload 2' in log.read_text())
        c = HTTPConnection('127.0.0.1', port, timeout=3)
        c.request('GET', '/out/debug/main.mjs')
        response = c.getresponse()
        assert response.getheader('SourceMap') == '/__naxus/2/main.mjs.map'
        js = response.read()
        assert b" + 27)" in js and b" + 23)" not in js
        c.close()
        time.sleep(.4)
        assert 'Reload 3' not in log.read_text()
        print('Save during build published only the latest revision')
    finally:
        pause.unlink(missing_ok=True)
        server.terminate()
        server.wait(timeout=5)


def template_edits(sdk, tmp, name='templates'):
    app = tmp / name
    shutil.copytree(Path(__file__).resolve().parents[2] / 'examples' / name, app,
                    ignore=shutil.ignore_patterns('out', '.naxus'))
    (app / 'index.html').write_text('<!doctype html><body></body>')
    html = app / ('features/profile/profile.html' if name == 'forms' else 'features/search/search.html')
    valid = html.read_text()
    html.unlink()
    log = tmp / (name + '.log')
    env = dict(os.environ, PATH='/usr/bin:/bin')
    cli = sdk / 'bin/naxus'
    with log.open('w') as output:
        server = subprocess.Popen([cli, 'debug', '--port', '0'], cwd=app, env=env,
                                  stdout=output, stderr=subprocess.STDOUT)
    try:
        until(lambda: 'Build failed' in log.read_text())
        port = int(log.read_text().splitlines()[0].rsplit(':', 1)[1].strip('/'))

        def get(path):
            client = HTTPConnection('127.0.0.1', port, timeout=3)
            client.request('GET', path)
            response = client.getresponse()
            body = response.read()
            client.close()
            assert response.status == 200, (path, response.status)
            return response.getheader('SourceMap'), body

        html.write_text(valid)
        until(lambda: 'Reload 1' in log.read_text())
        path = '/out/debug/main.mjs'
        url, js = get(path)
        assert url == '/__naxus/1/main.mjs.map'
        mapping = json.loads(get(url)[1])
        assert all(not name.endswith('.html') for name in mapping['sources'])
        assert valid not in mapping['sourcesContent']
        subprocess.run([cli, 'build', '--release'], cwd=app, env=env, check=True)
        assert js == (app / 'out/release/main.mjs').read_bytes() == (app / 'out/debug/main.mjs').read_bytes()
        assert all(token not in js for token in (b'sourceMappingURL', b'__naxus', b'location.reload', str(tmp).encode()))
        if name == 'store':
            tracks = mapping['x_naxus']['tracks']
            assert len(tracks) == 1 and tracks[0]['path'] == 'features/search/search.html', tracks
            assert tracks[0]['offset'] == valid.index('city.id'), tracks
            assert f",{tracks[0]['id']},()=>".encode() in js
            state = app / 'features/search/search-state.nx'
            original = state.read_text()
            state.write_text(original.replace('return model.query;', 'return this.keyword();'))
            until(lambda: 'cyclic Selector' in log.read_text())
            assert get(path) == (url, js)
            state.write_text(original.replace('大阪', '大阪市'))
            until(lambda: 'Reload 2' in log.read_text())
            new_url, new_js = get(path)
            assert new_url == '/__naxus/2/main.mjs.map' and new_js != js
            assert '大阪市'.encode() in new_js
            print('Store: selector recovery, State reload, Source Map header and JS equality passed')
            return
        if name == 'forms':
            html.write_text(valid.replace('[(value)]="query"', '[(value)]="agree"'))
            until(lambda: 'expected string, got boolean' in log.read_text())
            assert get(path) == (url, js)
            html.write_text(valid.replace('氏名', 'お名前'))
            until(lambda: 'Reload 2' in log.read_text())
            new_url, new_js = get(path)
            assert new_url == '/__naxus/2/main.mjs.map' and 'お名前'.encode() in new_js
            print('Forms: HTML error recovery, Source Map header and JS equality passed')
            return
        if name == 'components':
            html.write_text(valid.replace('="first"', '="1"'))
            until(lambda: 'expected string, got int' in log.read_text())
            assert get(path) == (url, js)
            html.write_text(valid.replace('都市名検索', '都道府県検索'))
            until(lambda: 'Reload 2' in log.read_text())
            new_url, new_js = get(path)
            assert new_url == '/__naxus/2/main.mjs.map' and new_js != js
            assert '都道府県検索'.encode() in new_js
            print('Mounted search: HTML reload, preservation on error, Source Map header and JS equality passed')
            return
        html.write_text('<input [value]="count">')
        until(lambda: 'expected string, got int' in log.read_text())
        assert 'search.html\n1\n17\n' in log.read_text(), log.read_text()
        assert get(path) == (url, js)
        html.write_text(valid + '<p>{{ count }}</p>')
        until(lambda: 'Reload 2' in log.read_text())
        assert get(path) == ('/__naxus/2/main.mjs.map', js)
        html.unlink()
        until(lambda: log.read_text().count('Build failed') >= 3)
        html.write_text(valid)
        until(lambda: 'Reload 3' in log.read_text())
        print('External template edits, missing files and recovery passed')
    finally:
        server.terminate()
        server.wait(timeout=5)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    parser.add_argument('--chrome', default=os.environ.get('CHROME') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    options = parser.parse_args()
    with TemporaryDirectory() as tmp:
        verify(options.sdk.resolve(), options.chrome, Path(tmp).resolve())
        save_during_build(options.sdk.resolve(), Path(tmp).resolve())
        template_edits(options.sdk.resolve(), Path(tmp).resolve())
        template_edits(options.sdk.resolve(), Path(tmp).resolve(), 'components')
        template_edits(options.sdk.resolve(), Path(tmp).resolve(), 'store')
        template_edits(options.sdk.resolve(), Path(tmp).resolve(), 'forms')
