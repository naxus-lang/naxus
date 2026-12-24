"""Only SDK commands drive Chrome. Disposable observers measure real effects."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Queue
import runpy
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit

STATE = runpy.run_path(str(Path(__file__).with_name("test-state-debug.py")))
DEBUG = STATE["COMP"]["DEBUG"]
ENV = STATE["COMP"]["ENV"]
fixture = STATE["fixture"]


class Client(DEBUG["Client"]):
    op = 0

    def read(self):
        msg = super().read()
        raw = json.dumps(msg, ensure_ascii=False)
        for secret in ('private-', '東京', '大阪', '札幌', '名古屋', '一覧 Store'):
            assert secret not in raw, 'leaked test data'
        return msg

    def ready(self):
        event = self.event('ready')
        self.page = dict(epoch=event['epoch'], generation=event['generation'])
        self.port = urlsplit(event['url']).port

    def act(self, cmd, **fields):
        self.op += 1
        return self.call(cmd, **self.page, operationId=self.op, **fields)

    def wait(self, selector, condition='visible', **fields):
        self.call("wait", selector=selector, condition=condition, **self.page, **fields)

    def send(self, command, **fields):
        self.seq += 1
        self.proc.stdin.write((json.dumps(dict(id=self.seq, command=command, **fields)) + '\n').encode())
        return self.seq


@contextmanager
def session(sdk, app, api=None, headless=True):
    args = [sdk/'bin/naxus', 'debug']
    if headless:
        args.append('--headless')
    if api:
        args.extend(['--api-port', str(api.server_port)])
    with subprocess.Popen(args, cwd=app, env=ENV, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, bufsize=0) as proc:
        try:
            c = Client(proc)
            c.ready()
            yield c
            c.call('quit')
            assert proc.wait(timeout=8) == 0
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=8)


class API(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split('?')[0]
        self.server.received.put(path)
        if path == '/drop':
            self.close_connection = True
            return
        self.send_response({'/wrong':404, '/go':302}.get(path, 200))
        if path == '/go':
            self.send_header('Location', '/ok')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', '2')
        self.end_headers()
        self.wfile.write(b"ok")


def instrument(app, api, body):
    html = app/'index.html'
    base = f'http://127.0.0.1:{api.server_port}'
    html.write_text(html.read_text() + body.replace('API_ORIGIN', base))


def city(sdk, root, api):
    app = fixture(root, 'store')
    # Reuse only the passive setter counters from the earlier driver.
    instrument(app, api, STATE['DRIVER'].split('addEventListener("load"')[0] + """
addEventListener("load", () => {
  const input = document.querySelector("#search input");
  const p = document.querySelectorAll("#search p");
  const nodes = [input, p[0].childNodes[1], p[1].childNodes[1], p[0]];
  const sample = () => nodes.map(n => {const v = writes.get(n)||0; writes.delete(n); return v}).join("");
  sample();
  input.addEventListener("input", e => requestAnimationFrame(() =>
    fetch("API_ORIGIN/read/" + e.isTrusted + "/" + document.querySelectorAll("li").length + "/" + sample())));
});
</script>""")
    with session(sdk, app, api) as c:
        c.wait('#search input')
        DEBUG['parity'](sdk/'bin/naxus', app, ENV, c.port)
        key = c.call('find', selector='#search input')['result']['elementId']
        c.call('diff')
        for index, (word, count, writes) in enumerate([
                ('東京', 1, '0111'), ('大阪', 1, '0101'), ('札幌', 0, '0111'), ('名古屋', 0, '0101')], 1):
            c.act('fill', elementId=key, text=word)
            c.wait('#search li', 'count', expected=count)
            assert api.received.get(timeout=5) == f'/read/true/{count}/{writes}'
            if count:
                c.wait('#search li', 'textEquals', text=word)
            if index == 1:
                old = c.call('find', selector='#search li')['result']['elementId']
            if index == 2:
                c.call('inspect', elementId=old, epoch=1, error='stale-element')
            delta = c.call('diff')
            assert delta['actions'] == 1 and delta['complete'], delta
            if index in (2, 4):
                rows = [r for r in STATE['events'](c, actionId=index) if r['event'] == 'domWrite']
                assert len(rows) == delta['writes'], delta
                assert [sum((r['instance'], r['binding']) == k for r in rows)
                        for k in [(2,4),(1,10),(1,15),(1,8)]] == [0,1,0,1]
                a = STATE['history'](c)[-1]
                assert a['selectors'][-1]['result'] == ('equal' if index == 2 else 'skipped')
        c.call('fill', elementId=key, operationId=c.op, text='private-test', **c.page, error='duplicate-operation')
        assert len(c.call('operationHistory')['operations']) == 4
        c.act('click', selector='#search button', error='ambiguous-element')
        c.act('click', selector='#search button', index=1)
        c.wait('#search li', 'count', expected=3)
        c.call('assert', selector='#search li', condition='count', expected=2, error='assertion-failed')
        c.call('find', selector='input[value=private-test]', error='invalid-selector')
        c.call('click', selector='#search button', generation=1, operationId=100, error='epoch-required')
        c.call('fill', selector='input', text='private-value', operationId=100, epoch=1, error='generation-required')
        c.call('press', selector='input', key='Meta', operationId=100, **c.page, error='invalid-key')
        c.proc.stdin.write(b'{"id":900,"command":"find","comm\\u0061nd":"click"}\n')
        assert c.read()['error'] == 'invalid-request'
        c.wait('#missing', timeoutMs=70, error='timeout')
        pending = c.send('wait', selector='#missing', condition='visible')
        cancel = c.send('cancel')
        result = c.read()
        assert result['id'] == pending and result['error'] == 'cancelled', result
        assert c.read()['id'] == cancel
        c.act('reload')
        c.ready()
        assert c.page == dict(generation=1, epoch=2)
        c.call('inspect', elementId=key, epoch=1, error='stale-epoch')
        c.call('click', selector='button', operationId=1, **c.page, error='duplicate-operation')
    print('City: trusted input, setter and trace parity, cursor, identity, cancellation and reload passed', flush=True)


def site(sdk, root, api):
    app = STATE['HMR']['fixture'](root, 'site')
    entry = app/'main.nx'
    entry.write_text(entry.read_text().replace('return 0.0;', 'this.ui.mount<AppComponent>("other");return 0.0;'))
    instrument(app, api, """<script>
let old;
addEventListener("input", () => requestAnimationFrame(() => {
  const rows = [...document.querySelectorAll("#app li")];
  const other = document.querySelector("#other input").value;
  fetch("API_ORIGIN/site/" + (old ? rows.every((n,i)=>n===old[1-i]) : rows.length) + "/" + (other===""));
  old = rows;
}));
</script>""")
    with session(sdk, app, api) as c:
        target = '#app input[type=search]'
        c.wait(target)
        assert c.call('find', selector='input[type=search]')['result']['count'] == 2
        for value, mark in [('Store 一覧','2'), ('一覧 Store','true')]:
            c.act('fill', selector=target, text=value)
            assert api.received.get(timeout=5) == '/site/'+mark+'/true'
        rows = STATE['events'](c, actionId=2)
        assert [sum(r['event'] == event for r in rows) for event in ('reuse','move')] == [2,1]
    print('Site: two hosts and independent keyed node identity passed', flush=True)


def forms(sdk, root, api):
    app = fixture(root, 'forms')
    instrument(app, api, """<input type=password id=pass><button hidden id=hidden>hidden</button>
<div style="position:relative"><button id=under>under</button><div style="position:absolute;inset:0"></div></div>
<script>
for (const event of ['compositionstart','compositionend']) addEventListener(event,e=>
  fetch("API_ORIGIN/"+event+"/"+(event==="compositionstart" ? e.isTrusted : e.data==="入力")));
</script>""")
    with session(sdk, app, api) as c:
        name = '#profile form input'
        c.wait('form')
        c.act('click', selector='button[type=submit]', error='element-disabled')
        c.act('fill', selector='#pass', text='private-denied', error='restricted-element')
        c.act('click', selector='#hidden', error='element-hidden')
        c.act('click', selector='#under', error='element-obscured')
        c.act('fill', selector=name, index=0, text='private-test')
        c.wait(name, 'focused', index=0)
        c.act('press', selector=name, index=0, key='Tab')
        c.wait('select', 'focused')
        c.act('select', selector='select', option=2)
        c.wait('select', 'selected', expected=2)
        c.act('click', selector='form input[type=checkbox]')
        c.wait('form input[type=checkbox]', 'checked')
        c.wait('button[type=submit]', 'enabled')
        c.act('compose', selector='textarea', text='にゅう')
        assert api.received.get(timeout=5) == '/compositionstart/true'
        c.act('commit', selector='textarea', text='入力')
        observed = api.received.get(timeout=5)
        assert observed == '/compositionend/true', observed
        c.call('operationHistory')
        assert [a['changedFields'] for a in STATE['history'](c)][:3] == [['title'], ['city'], ['active']]
    print('Forms: protected fields, visibility, focus, select, checkbox and CDP composition passed', flush=True)


def pause(sdk, root, api):
    app = fixture(root, 'browser')
    with session(sdk, app) as c, session(sdk, app) as other:
        assert c.port != other.port
        c.wait('#query')
        other.wait('#query')
        c.call('break', file='main.nx', line=10, column=46)
        action = c.send('fill', selector='#query', text='京', operationId=1, **c.page)
        msg = c.read()
        finished = msg.get('id') == action
        if finished:
            assert msg['ok']
            msg = c.read()
        assert msg['event'] == 'paused', msg
        c.call('stack', pauseId=msg['pauseId'])
        c.call('find', selector='#query', error='paused')
        other.act('fill', selector='#query', text='大阪')
        other.wait('#total', 'textEquals', text='40')
        resume = c.send('continue', pauseId=msg['pauseId'])
        answers = [c.read() for _ in range(1 if finished else 2)]
        assert {r['id'] for r in answers} == ({resume} if finished else {action, resume})
        assert all(r['ok'] for r in answers)
        c.wait('#total', 'textEquals', text='30')
        assert not c.call('networkHistory')['requests']
        assert len(other.call('operationHistory')['operations']) == 1
    print('Independent simultaneous SDK sessions, pause, continue and state isolation passed', flush=True)


def network(sdk, root, api):
    app = fixture(root, 'browser')
    instrument(app, api, """<button id="load">Load</button><output id="status"></output>
<script>
document.querySelector('#load').onclick = async () => {
  try {
    const r = await fetch('API_ORIGIN/wrong?private-parameter');
    await r.text();
    document.querySelector('#status').textContent = r.ok ? 'loaded' : 'failed';
  } catch {document.querySelector('#status').textContent = 'offline'}
};
</script>""")
    html = app/'index.html'
    with session(sdk, app, api) as c:
        def replay(path, status, label):
            c.wait('#load')
            c.act('click', selector='#load')
            c.wait('#status', 'textEquals', text=label)
            assert api.received.get(timeout=5) == path
            c.call('wait', condition='http', networkId=1, expected=status, timeoutMs=2000)
            return c.call('networkHistory')['requests']
        rows = replay('/wrong', 404, 'failed')
        assert len(rows) == 1 and rows[0]['outcome'] == 'http-error', rows
        assert rows[0]['origin'] == 'api' and rows[0]['resourceType'] == 'Fetch'
        c.call('assert', condition='http', networkId=1, expected=200, error='unexpected-status')
        html.write_text(html.read_text().replace('/wrong?', '/ok?'))
        c.ready()
        assert c.page == dict(generation=2, epoch=2)
        c.call('click', selector='#load', generation=1, epoch=1, operationId=2, error='stale-generation')
        rows = replay('/ok', 200, 'loaded')
        assert len(rows) == 1 and rows[0]['outcome'] == 'success'
        html.write_text(html.read_text().replace('/ok?', '/go?'))
        c.ready()
        c.act('click', selector='#load')
        c.call('wait', condition='http', networkId=2, expected=200, timeoutMs=2000)
        assert [api.received.get(timeout=5) for _ in range(2)] == ['/go','/ok']
        rows = c.call('networkHistory')['requests']
        assert rows[0]['outcome'] == 'redirect' and rows[1]['previous'] == 1
        html.write_text(html.read_text().replace('/go?', '/drop?'))
        c.ready()
        c.act('click', selector='#load')
        c.wait('#status', 'textEquals', text='offline')
        assert c.call('networkHistory')['requests'][0]['outcome'] == 'network-error'
    while not api.received.empty():
        assert api.received.get_nowait() == '/drop'
    with session(sdk, app) as c:
        c.act('click', selector='#load')
        c.wait('#status', 'textEquals', text='offline')
        assert api.received.empty()
    print('Network: 404, fix, replay, 200, redirects, transport failure and origin policy passed', flush=True)


def keyboard(sdk, root, api):
    app = fixture(root, 'browser')
    html = app/'index.html'
    html.write_text(html.read_text() + r'''<textarea id="box"></textarea><p id="out"></p>
<script>
let box=document.querySelector("#box")
box.addEventListener("input", ()=>document.querySelector("#out").textContent=box.value==="x\n"?"ok":box.value.length.toString())
</script>''')
    with session(sdk, app) as c:
        c.wait('#box')
        c.act('fill', selector='#box', text='x')
        c.act('press', selector='#box', key='Enter')
        c.wait('#out', 'textEquals', text='ok', timeoutMs=300)
        print('Enter passed', flush=True)
        c.act('fill', selector='#box', text='')
        c.wait('#out', 'textEquals', text='0')
        c.act('fill', selector='#box', text='\\"\n\U00020000')
        c.wait('#out', 'textEquals', text='5')
        wait = c.send('wait', selector='#missing', condition='visible', timeoutMs=800)
        c.call('pause')
        paused = c.event('paused')
        time.sleep(1)
        c.call('continue', pauseId=paused['pauseId'])
        t = time.monotonic()
        done = c.read()
        assert done['id'] == wait and done['error'] == 'timeout' and time.monotonic() - t > 0.3, done
        print('Paused wait, timeout and UTF-8 passed', flush=True)
        entry = app/'main.nx'
        orig = entry.read_text()
        entry.write_text('class App { run() { return missing; } }')
        c.event('buildFailed')
        c.wait('#query')
        entry.write_text(orig + '\n')
        c.ready()
        assert c.page == dict(epoch=2, generation=2), c.page
        c.wait('#query')
        print('Build failure and recovery passed', flush=True)


def rings(sdk, root, api):
    app = fixture(root, 'browser')
    instrument(app, api, """<button id="burst">burst</button>
<script>
document.querySelector("#burst").onclick = async () => {
  for (let i=0;i<130;i++) {
    await Promise.all(Array.from({length:16},(_,j)=>
      fetch("/out/debug/main.mjs",{cache:"no-store"}).then(r=>r.text())));
  }
  document.querySelector("#burst").textContent="done";
};
</script>""")
    with session(sdk, app) as c:
        c.wait('#query')
        for i in range(1025):
            c.act('fill', selector='#query', text=str(i))
        ops = c.call('operationHistory', limit=1)
        assert ops['dropped'] == 1 and ops['operations'][0]['operationId'] == 2
        c.call('fill', selector='#query', text='private-repeat', operationId=1,
               **c.page, error='duplicate-operation')
        c.act('click', selector='#burst')
        c.wait('#burst','textEquals', text='done', timeoutMs=30000)
        c.call('wait', condition='http', networkId=2080, expected=200)
        net = c.call('networkHistory', limit=2)
        assert net['dropped'] == 32 and net['sequence'] == 34 and net['complete'], net
        c.call('assert', condition='http', networkId=1, expected=200, error='history-expired')
    print('Bounded 1024 operations, 2048 HTTP hops and replay guard after wrap passed', flush=True)


def headed(sdk, root, api):
    app = fixture(root, 'browser')
    with session(sdk, app, headless=False) as c:
        c.wait('#query')
        c.act('fill', selector='#query', text='大阪')
        c.wait('#total', 'textEquals', text='40')
        c.act('click', selector='#clear')
        c.wait('#total', 'textEquals', text='70')
    print('Visible Chrome passed', flush=True)


def main(sdk, names):
    with ThreadingHTTPServer(('127.0.0.1', 0), API) as api:
        api.received = Queue()
        thread = Thread(target=api.serve_forever, daemon=True)
        thread.start()
        try:
            for case in [city, site, forms, pause, network, keyboard, rings, headed]:
                if case is headed and 'headed' not in names:
                    continue
                if not names or case.__name__ in names:
                    with TemporaryDirectory() as root:
                        case(sdk, Path(root), api)
                    assert api.received.empty()
        finally:
            api.shutdown()
            thread.join()


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve(), sys.argv[2:])
