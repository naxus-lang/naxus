"""Run the article app against a disposable PostgreSQL cluster and loopback-only API."""
import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import tempfile
import threading
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
cluster = runpy.run_path(str(ROOT / 'scripts/test-web-pg.py'))['cluster']
dev = runpy.run_path(str(Path(__file__).with_name('test-dev.py')))
until = dev['until']
ignore = shutil.ignore_patterns('out', '.naxus')


def request(port, path, data=None):
    conn = HTTPConnection('127.0.0.1', port, timeout=10)
    try:
        conn.request('GET' if data is None else 'POST', path, data, {'Content-Type': 'application/json'})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


@contextmanager
def api(work, sdk, env, sql):
    sql('CREATE DATABASE naxus_cqrs')
    env['PGDATABASE'] = 'naxus_cqrs'
    folder = work / 'cqrs-strict'
    shutil.copytree(ROOT / 'examples/cqrs-strict', folder, ignore=ignore)
    subprocess.run(['psql', '-X', '-v', 'ON_ERROR_STOP=1', '-f', folder / 'schema.sql'],
                   env=env, check=True, stdout=subprocess.DEVNULL)
    sql("""INSERT INTO articles(slug,title,description,body) VALUES
        ('sample','初期タイトル','概要','本文'), ('second','別の記事','二','別の本文')""")
    local = work / 'sdk'
    for name in ('runtime', 'lib', 'packages'):
        shutil.copytree(sdk / name, local / name)
    runtime = local / 'runtime/naxus_http.c'
    source = runtime.read_text()
    assert 'htonl(INADDR_ANY)' in source
    runtime.write_text(source.replace('htonl(INADDR_ANY)', 'htonl(INADDR_LOOPBACK)'))
    entry = folder / 'http/main.nx'
    with socket.socket() as reserved:
        reserved.bind(('127.0.0.1', 0))
        port = reserved.getsockname()[1]
        assert '19083' in entry.read_text()
        entry.write_text(entry.read_text().replace('19083', str(port)))
        subprocess.run([sdk / 'bin/naxus-compiler', 'build', entry, local, work / 'api'],
                       check=True, cwd=work, timeout=60)
    proc = subprocess.Popen([work / 'api/naxus'], cwd=work, env=env)
    try:
        def ready():
            assert proc.poll() is None
            try:
                return request(port, '/articles/status')[0] == 200
            except ConnectionRefusedError:
                return False
        until(ready)
        yield port
    finally:
        proc.terminate()
        proc.wait(timeout=5)


class Gateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, content, mime):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/out/debug/main.mjs':
            return self.reply(200, (self.server.app / path[1:]).read_bytes(), 'text/javascript')
        if path == '/' or path.startswith('/articles/'):
            return self.reply(200, (self.server.app / 'index.html').read_bytes(), 'text/html; charset=utf-8')
        if path == '/api/articles' or path.startswith('/api/articles/'):
            return self.forward(path[4:], None)
        self.send_error(404)

    def do_POST(self):
        if self.path != '/api/articles/update' or self.headers.get('Origin') != self.server.origin:
            return self.send_error(403)
        size = int(self.headers.get('Content-Length', '0'))
        if not 0 < size <= 65536:
            return self.send_error(400)
        self.forward('/articles/update', self.rfile.read(size))

    def forward(self, path, data):
        server = self.server
        if server.api is None:
            if path != '/articles' or data is not None:
                return self.send_error(404)
            rows = [{'slug': slug} for slug in server.slugs]
            return self.reply(200, json.dumps(rows).encode(), 'application/json')
        fault, server.fault = server.fault, ''
        if fault == 'before':
            return
        if fault == 'invalid':
            data = b'{}'
        status, body = request(server.api, path, data)
        if data is not None:
            server.updates.append(status)
        if fault == 'malformed':
            body = b'{bad'
        if fault == 'after':
            return
        if fault == 'delay':
            server.started.set()
            server.resume.wait(8)
        self.reply(status, body, 'application/json' if status == 200 else 'text/plain')


@contextmanager
def gateway(work, sdk, port):
    app = work / 'app'
    shutil.copytree(ROOT / 'examples/article-app', app, ignore=ignore)
    subprocess.run([sdk / 'bin/naxus', 'build'], cwd=app, check=True)
    subprocess.run([sdk / 'bin/naxus', 'build', '--release'], cwd=app, check=True)
    assert (app / 'out/debug/main.mjs').read_bytes() == (app / 'out/release/main.mjs').read_bytes()
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as server:
        server.app, server.api = app, port
        server.origin = 'http://127.0.0.1:' + str(server.server_port)
        server.fault, server.updates = '', []
        server.started, server.resume = threading.Event(), threading.Event()
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server
        finally:
            server.resume.set()
            server.shutdown()
            thread.join()


def check_list(work, server, chrome):
    server.slugs = ['first', 'second']
    with dev['tab'](chrome, work / 'list-profile', server.origin) as ev:
        def expect(slugs, message):
            until(lambda: ev('Array.from(document.querySelectorAll("li a"), a => a.textContent)') == slugs
                  and ev('document.querySelector("main p")?.textContent') == message)

        def reload(slugs):
            server.slugs = slugs
            ev('document.querySelector("button").click()')

        expect(server.slugs, '')
        reload(['duplicate', 'duplicate'])
        expect(['first', 'second'], '一覧を取得できませんでした')
        reload(['recovered'])
        expect(['recovered'], '')
        reload([])
        expect([], '記事はありません')
        print('duplicate slugs preserve the last valid list, recovery and empty list passed')


def check(work, server, sql, chrome):
    def row():
        status, body = request(server.api, '/articles/sample')
        db = json.loads(sql("""SELECT row_to_json(a) FROM
            (SELECT id,slug,title,description,body,version,"createdAt"::text,"updatedAt"::text
             FROM articles WHERE slug='sample') a"""))
        assert status == 200 and json.loads(body) == db, (status, body, db)
        return db

    with dev['tab'](chrome, work / 'chrome', server.origin, commands=True) as (ev, send):
        def wait(expr):
            try:
                until(lambda: ev(expr))
            except AssertionError:
                print(expr, ev('document.body.innerText'), flush=True)
                raise

        def message(text):
            wait('document.querySelector("[role=status]")?.textContent.includes(' + json.dumps(text) + ')')

        def click(selector='button'):
            ev('document.querySelector(' + json.dumps(selector) + ').click()')

        def edit(key, text):
            ev('(()=>{let el=document.getElementById(' + json.dumps(key) + ');el.value=' +
               json.dumps(text) + ';el.dispatchEvent(new Event("input",{bubbles:true}))})()')

        def screen():
            return ev('["title","description","body"].map(k=>document.getElementById(k)?.value)')

        def equal(version):
            data = row()
            assert data['version'] == version and screen() == [data[k] for k in ('title','description','body')], (data, screen())
            assert '編集中の版 ' + str(version) in ev('document.body.innerText')
            print('UI = API = DB, version', version, flush=True)

        wait('document.querySelectorAll("li a").length===2')
        status, articles = request(server.api, '/articles')
        slugs = sql("SELECT slug FROM articles ORDER BY slug").splitlines()
        assert status == 200 and sorted(a['slug'] for a in json.loads(articles)) == slugs
        assert ev('Array.from(document.querySelectorAll("li a"),a=>a.textContent).sort()') == slugs
        server.fault = 'malformed'
        click()
        wait('document.body.innerText.includes("一覧を取得できません")')
        click()
        wait('!document.body.innerText.includes("一覧を取得できません")')
        click('a[href="/articles/sample"]')
        message('取得済み')
        equal(1)
        send('Page.reload')
        wait('Number(sessionStorage.loads)>=2')
        message('取得済み')
        equal(1)
        edit('title', '')
        click()
        message('タイトルを入力')
        assert not server.updates
        edit('title', '東京 "記事"')
        edit('description', "reader's copy")
        edit('body', '一行目\n二行目\\末尾')
        click()
        message('保存しました')
        equal(2)
        send('Page.reload')
        wait('Number(sessionStorage.loads)>=3')
        message('取得済み')
        equal(2)
        edit('title', '未保存')
        draft = screen()
        server.fault = 'invalid'
        click()
        message('拒否')
        assert screen() == draft and row()['version'] == 2
        sql("ALTER TABLE articles ADD CONSTRAINT fail_update CHECK (title <> '未保存')")
        click()
        message('更新エラー')
        assert screen() == draft and row()['version'] == 2
        sql('ALTER TABLE articles DROP CONSTRAINT fail_update')
        click()
        message('未反映')
        assert screen() == draft
        server.fault = 'before'
        click()
        message('不明')
        assert screen() == draft and row()['version'] == 2
        click()
        message('未反映')
        assert screen() == draft
        server.fault = 'after'
        click()
        message('不明')
        assert screen() == draft and row()['version'] == 3
        # An unavailable read must leave the outcome unknown, including across repeated retries.
        server.fault = 'before'
        click()
        message('取得できません')
        assert screen() == draft and ev('document.querySelector("button").textContent') == '保存結果を再取得'
        click()
        message('一致')
        equal(3)
        assert server.updates == [200,400,500,200], server.updates
        edit('title', '競合下書き')
        sql("UPDATE articles SET title='別の更新',version=version+1 WHERE slug='sample'")
        click()
        message('競合')
        assert screen()[0] == '競合下書き' and server.updates[-1] == 409
        assert '別の更新' in ev('document.body.innerText')
        click()
        message('取得済み')
        equal(4)
        click('nav a')
        wait('document.querySelectorAll("li a").length===2')
        ev("""window.aborted = 0;
            const realFetch = window.fetch;
            window.fetch = (url, options) => {
              options.signal.addEventListener('abort', () => window.aborted++);
              return realFetch(url,options);
            }""")
        server.fault = 'delay'
        click('a[href="/articles/second"]')
        assert server.started.wait(4)
        ev('history.back()')
        wait('document.querySelectorAll("li a").length===2')
        click('a[href="/articles/sample"]')
        message('取得済み')
        wait("window.aborted===1")
        server.resume.set()
        equal(4)
        ev('history.back()')
        wait('document.querySelectorAll("li a").length===2')
        server.started.clear()
        server.resume.clear()
        server.fault = 'delay'
        click()
        assert server.started.wait(4)
        click()
        wait("window.aborted===2")
        server.resume.set()
        click('a[href="/articles/sample"]')
        message('取得済み')
        edit('title', '手動で統合')
        sql("UPDATE articles SET title='他の版',version=version+1 WHERE slug='sample'")
        click()
        message('競合')
        click('section button:last-child')
        assert screen()[0] == '手動で統合' and row()['version'] == 5
        click()
        message('保存しました')
        equal(6)
        # Exercise a real browser disconnect. Stay offline until the first reconciliation fails.
        send('Network.enable')
        edit('title', 'ネットワーク復旧後の保存')
        send('Network.emulateNetworkConditions', offline=True, latency=0, downloadThroughput=-1, uploadThroughput=-1)
        click()
        message('不明')
        click()
        message('取得できません')
        assert screen()[0] == 'ネットワーク復旧後の保存' and row()['version'] == 6
        send('Network.emulateNetworkConditions', offline=False, latency=0, downloadThroughput=-1, uploadThroughput=-1)
        click()
        message('未反映')
        assert screen()[0] == 'ネットワーク復旧後の保存'
        click()
        message('保存しました')
        equal(7)
        send('Page.navigate', url=server.origin+'/articles/missing')
        message('見つかりません')
        print('400, rollback, disconnect before/after commit, 409, stale route, 404 passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--serve', action='store_true')
    modes.add_argument('--list-only', action='store_true', help='test list responses without PostgreSQL')
    parser.add_argument('--chrome', default=os.environ.get('CHROME') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    args = parser.parse_args()
    sdk = args.sdk.resolve()
    if not args.serve:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            with gateway(work, sdk, None) as server:
                check_list(work, server, args.chrome)
        if args.list_only:
            raise SystemExit(0)
    with tempfile.TemporaryDirectory() as tmp, cluster() as (env, sql):
        work = Path(tmp).resolve()
        with api(work, sdk, env, sql) as port, gateway(work, sdk, port) as server:
            if args.serve:
                print(server.origin, flush=True)
                try:
                    threading.Event().wait()
                except KeyboardInterrupt:
                    pass
            else:
                check(work, server, sql, args.chrome)
