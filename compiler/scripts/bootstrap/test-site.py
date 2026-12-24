"""Run the site example against a development SDK, with Chrome and no Node."""
import argparse
from http.client import HTTPConnection
from http.server import HTTPServer
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep
from urllib.parse import urlsplit

from js_browser import cli, PROFILES

ROUTING = runpy.run_path(str(Path(__file__).with_name('test-routing.py')))
SITE = ROUTING['EXAMPLES'] / 'site'
tab, until = ROUTING['tab'], ROUTING['until']
CASES = [
    ('', [1, 2, 3, 4, 5, 6]), (' 　', [1, 2, 3, 4, 5, 6]),
    (' Store  一覧 ', [2, 1]), ('一覧　sTORE', [1, 2]),
    ('入', [2, 5, 3, 6]), ('Store 入門', [2]), ('Store 画面', []),
    ('入力', [3, 6]), ('<b>Store</b>', []), ('𐐀', []),
]


def portable(sdk, root):
    # Use the identical search source and inputs. JS List operations currently
    # require a mounted application, so compare them in the real browser below.
    work = root / 'native'
    work.mkdir()
    shutil.copyfile(SITE / 'features/search/document-search.nx', work / 'document-search.nx')
    (work / 'naxus.toml').write_text('name="lookup"\nversion="1"\ntype="application"\n'
                                     'target="native"\nentry="main.nx"\n')
    calls = ''.join(f'    this.check(index, "{q}");\n' for q, _ in CASES)
    (work / 'main.nx').write_text('''import { DocumentSearch } from './document-search.nx';

class App {
  constructor(private search: DocumentSearch) {}

  check(index: List<string>, query: string): void {
    let ids = this.search.find(index, query);
    console.log(ids.length());
    for (let i = 0; i < ids.length(); i = i + 1) { console.log(ids[i]); }
  }

  run() {
    let index = this.search.index();
''' + calls + '''    return 0.0;
  }
}
''')
    expected = [x for _, ids in CASES for x in [len(ids), *ids]]
    for profile, flags in PROFILES:
        cli(sdk, work, 'build', *flags)
        run = subprocess.run([work / 'out' / profile / 'lookup'], timeout=10,
                             check=True, capture_output=True, text=True)
        assert not run.stderr and list(map(int, run.stdout.splitlines())) == expected, run
        print(profile, 'Native search passed', flush=True)


def diagnostics(sdk, app):
    search = app / 'features/search/search-component.nx'
    html = search.with_name('search.html')
    cases = [
        (search, 'scope: SearchScope,', '', 'missing DI scope'),
        (search, 'query: value', 'query: 1', 'field type mismatch'),
        (search, 'SearchState.keyword', 'AppearanceState.theme', 'expected Selector reference'),
        (html, 'doc.title', 'doc.absent', 'absent'),
    ]
    cli(sdk, app, 'build')
    js = app / 'out/debug/main.mjs'
    saved = js.read_bytes()
    for file, old, new, reason in cases:
        valid = file.read_text()
        assert old in valid
        changed = valid.replace(old, new, 1)
        if new == 'AppearanceState.theme':
            changed = "import { AppearanceState } from '../appearance/appearance-state.nx';\n" + changed
        file.write_text(changed)
        diagnostic = cli(sdk, app, 'check', fail=True)
        assert reason in diagnostic and str(file) in diagnostic, diagnostic
        assert cli(sdk, app, 'build', fail=True) == diagnostic and js.read_bytes() == saved
        file.write_text(valid)
        cli(sdk, app, 'build')
        assert js.read_bytes() == saved
    print(len(cases), 'paired failures, last good output and recovery passed', flush=True)
    return saved


def snippets(sdk, root, texts):
    for i, (text, lines) in enumerate(zip(texts, (2, 6, 3)), 1):
        assert len(text.splitlines()) == lines, text
        # The two statement examples fit inside App.run().
        if i != 2:
            text = 'class App { run() {\n' + text + 'return 0.0; } }'
        work = root / f'snippet-{i}'
        work.mkdir()
        (work / 'main.nx').write_text(text)
        (work / 'naxus.toml').write_text('name="sample"\nversion="1"\ntarget="native"\nentry="main.nx"\n')
        cli(sdk, work, 'build', '--release')
        run = subprocess.run([work / 'out/release/sample'], timeout=10, check=True, capture_output=True)
        assert (run.stdout, run.stderr) == (b'42\n', b''), run
    print('Three Chrome code samples compiled and printed 42', flush=True)


def development(sdk, chrome, app, js):
    with ROUTING['serve'](sdk, app) as url:
        def get(path):
            conn = HTTPConnection('127.0.0.1', urlsplit(url).port, timeout=5)
            conn.request('GET', path)
            res = conn.getresponse()
            body = res.read()
            conn.close()
            assert res.status == 200, (path, res.status)
            return res.getheader('SourceMap'), body

        module = '/out/debug/main.mjs'
        source_map, body = get(module)
        assert body == js and b'sourceMappingURL' not in body and b'/__naxus/' not in body
        mapping = json.loads(get(source_map)[1])
        assert mapping['file'] == 'main.mjs' and mapping['x_naxus']['tracks']
        log = app.parent / 'dev.log'
        html = app / 'features/home/home.html'
        original = html.read_text()
        with tab(chrome, app.parent / 'dev-profile', url) as ev:
            until(lambda: ev('document.querySelectorAll("li").length') == 6)
            texts = []
            for i in range(3):
                ev(f'document.querySelectorAll(".choices button")[{i}].click()')
                texts.append(ev('document.querySelector("code").textContent'))
            ev('document.querySelector("app-appearance button").click()')
            assert ev('document.querySelector("[data-theme]").dataset.theme') == 'light'
            assert ev('document.querySelector("code").textContent.includes("List<int>")')
            ev('window.box=document.querySelector("input"); box.value="Store 一覧";'
               'box.dispatchEvent(new Event("input"))')
            assert ev('document.querySelectorAll("li").length') == 2
            ev('window.rowsBefore=[...document.querySelectorAll("li")]')
            html.write_text(original.replace('ドキュメント', '{{ absent }}'))
            until(lambda: 'Build failed' in log.read_text())
            assert get(module) == (source_map, body)
            html.write_text(original.replace('ドキュメント', '記事一覧'))
            until(lambda: ev('document.querySelector("h1")?.textContent') == '記事一覧')
            assert ev('Number(sessionStorage.loads)') == 1
            assert ev('document.querySelector("[data-theme]").dataset.theme') == 'light'
            assert ev('document.querySelector("code").textContent.includes("List<int>")')
            assert ev('box === document.querySelector("input") && box.value === "Store 一覧"')
            ev('box.value="一覧 Store"; box.dispatchEvent(new Event("input"))')
            assert ev('[...document.querySelectorAll("li")].every((n,i)=>n===rowsBefore[1-i])')
            assert ev('document.querySelector("h1").textContent') == '記事一覧'
            ev('document.links[1].click(); history.back()')
            until(lambda: ev('document.querySelector("h1")?.textContent') == '記事一覧')
            assert ev('document.querySelectorAll("li").length') == 6
            assert ev('document.querySelector("[data-theme]").dataset.theme') == 'light'
            html.write_text(original.replace('ドキュメント', '<strong>記事一覧</strong>'))
            until(lambda: ev('document.querySelector("h1 strong")?.textContent') == '記事一覧')
            assert ev('Number(sessionStorage.loads)') == 2
            assert ev('document.querySelector("[data-theme]").dataset.theme') == 'dark'
            assert ev('document.querySelector(".choices button").disabled')
            html.write_text(original)
            until(lambda: ev('document.querySelector("h1")?.textContent') == 'ドキュメント')
            assert get(module)[1] == js
        print('Dev server parity, Source Map, reload and recovery passed', flush=True)
    snippets(sdk, app.parent, texts)


def exercise(ev, send):
    until(lambda: ev('window.outcome'))
    assert ev('outcome') == 'ok', ev('outcome')
    baseline = ev('probe()')
    assert baseline[1:] == [8, 0, 2, 2], baseline
    assert ev('input().value') == 'store 一覧'
    ev('input().focus();input().select();window.beforeIME=queries.length')
    send('Input.imeSetComposition', text='にゅう', selectionStart=0, selectionEnd=3)
    ev('theme();choose(3)')
    assert ev('[input().value,document.activeElement===input(),queries.length-beforeIME]') == ['にゅう', True, 0]
    send('Input.insertText', text='入力')
    assert ev('[input().value,queries.slice(beforeIME),rows.get(get("ul"))]') == ['入力', ['入力'], ['3', '6']]
    ev('theme();window.old=input();edit("保留");document.links[1].click()')
    assert ev('probe().slice(1)') == [4, 0, 2, 2]
    ev('window.beforeStale=queries.length;old.dispatchEvent(new Event("input"));history.back()')
    until(lambda: ev('location.pathname==="/" && !!input()'))
    assert ev('[queries.slice(beforeStale),input().value,get(".choices").children[2].disabled,'
              'get("[data-theme]").dataset.theme]') == [['', ''], '', True, 'light']
    assert ev('probe()') == baseline
    ev('history.forward()')
    until(lambda: ev('location.pathname==="/about" && !input()'))
    ev('document.links[0].click()')
    # Split into two groups to stay within Chrome's history mutation limit.
    for group in range(2):
        if group:
            sleep(10.2)
        ev('window.beforeVisits=queries.length;for(let i=0;i<50;i++){document.links[1].click();document.links[0].click()}')
        assert ev('queries.length-beforeVisits') == 100  # Two independent search screens per visit.
        assert ev('probe()') == baseline
    ev('for(let i=0;i<100;i++){nxUnmount("app");nxMount("app")}')
    assert ev('probe()') == baseline
    assert ev('get(".choices").children[2].disabled && get("[data-theme]").dataset.theme==="light"')
    ev('edit("旧");nxUnmount("app");nxUnmount("other")')
    assert ev('probe()') == [0, 0, 0, 0, 0], ev('probe()')
    assert not ev('window.errors.length'), ev('errors')


def browser(sdk, chrome, app):
    # Keep instrumentation out of both the example and the distributed SDK.
    main = app / 'main.nx'
    main.write_text(main.read_text().replace('return 0.0;', '''
    this.ui.unmount("unused");
    this.ui.mount<AppComponent>("other");
    return 0.0;'''))
    search = app / 'features/search/document-search.nx'
    search.write_text(search.read_text().replace('let terms = this.words(query);',
                                                 'console.log(query); let terms = this.words(query);'))
    buttons = app / 'features/examples/examples.html'
    buttons.write_text(buttons.read_text().replace('</div>', '''
      <button (click)="select(0)">low</button>
      <button (click)="select(4)">high</button>
    </div>'''))
    page = (app / 'index.html').read_text().replace('<script', '<div id="other"></div><script')
    before = (app / 'app/site.test.js').read_text()
    after = '\n'.join((app / 'features' / name / (name + '.test.js')).read_text()
                      for name in ('search', 'appearance', 'examples'))
    after += '''
Object.assign(window, {input, queries, rows, get, edit, theme, choose, probe, nxUnmount, nxMount, errors: []});
add.call(window, "error", e => errors.push(e.message));
(async () => {
  await testSearch(CASES);
  await testAppearance();
  await testExamples();
})().then(() => window.outcome="ok", e => window.outcome=e.stack);
'''.replace('CASES', json.dumps(CASES, ensure_ascii=False))
    with HTTPServer(('127.0.0.1', 0), ROUTING['Fixture']) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for profile, flags in PROFILES:
                cli(sdk, app, 'build', *flags)
                js = (app / 'out' / profile / 'main.mjs').read_text()
                server.files = {'/': ('text/html', page.encode()),
                                '/out/debug/main.mjs': ('text/javascript', (before + js + after).encode())}
                url = f'http://127.0.0.1:{server.server_port}/'
                with tab(chrome, app.parent / profile, url, commands=True) as (ev, send):
                    exercise(ev, send)
                print(profile, 'Chrome search, isolation, IME, recovery, 100 round trips and 100 remounts passed', flush=True)
        finally:
            server.shutdown()
            thread.join()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('sdk', type=Path)
    parser.add_argument('--chrome', default=os.environ.get('CHROME') or shutil.which('chromium')
                        or shutil.which('google-chrome') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    args = parser.parse_args()
    sdk = args.sdk.resolve()
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        app = shutil.copytree(SITE, root / 'site', ignore=ROUTING['IGNORE'])
        portable(sdk, root)
        js = diagnostics(sdk, app)
        cli(sdk, app, 'build', '--release')
        for profile, _ in PROFILES:
            out = app / 'out' / profile
            assert list(out.glob('*.mjs')) == [out / 'main.mjs']
            assert (out / 'main.mjs').read_bytes() == js
        development(sdk, args.chrome, app, js)
        browser(sdk, args.chrome, app)


if __name__ == '__main__':
    main()
