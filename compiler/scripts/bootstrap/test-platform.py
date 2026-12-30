"""Compile platform predicates and an opt-in server route with the self-hosted SDK."""
from http.server import HTTPServer
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

from js_browser import cli

ROUTING = runpy.run_path(str(Path(__file__).with_name('test-routing.py')))
PLATFORM = "import { Platform } from '@naxus/platform';\n"
RENDERER = "import { ServerRenderer } from '@naxus/ssr/server-renderer';\n"
MODE = "import { RenderMode } from '@naxus/router/render-mode';\n"


def predicates(sdk, app):
    app.mkdir()
    entry = app / 'main.nx'
    manifest = app / 'naxus.toml'
    config = 'name="probe"\nversion="1"\ntarget="{}"\n'
    program = PLATFORM + '''class App {
  run() {
    if (Platform.isServer()) {
      if (Platform.isBrowser()) { console.log("both"); }
      else { console.log("server-only"); }
    } else { console.log("other"); }
    if (Platform.isBrowser() == true) { console.log("browser-only"); }
    else { console.log("outside-browser"); }
    return 0.0;
  }
}'''
    for role in ('browser', 'native', 'server', 'native', 'browser'):
        source = program
        if role != 'browser':
            source = RENDERER + program
        if role == 'server':
            source = source.replace('class App {', 'class App { constructor(private renderer: ServerRenderer) {}')
        entry.write_text(source)
        manifest.write_text(config.format('js' if role == 'browser' else 'native'))
        cli(sdk, app, 'check')
        cli(sdk, app, 'build')
        if role == 'browser':
            js = (app / 'out/debug/main.mjs').read_text()
            assert 'browser-only' in js and 'other' in js
            assert all(dead not in js for dead in ('both', 'server-only', 'outside-browser', 'Platform', 'if (')), js
        else:
            expected = 'server-only' if role == 'server' else 'other'
            assert subprocess.check_output([app / 'out/debug/probe'], text=True) == expected + '\noutside-browser\n'
            cli(sdk, app, 'compile', 'main.nx', '-o', 'ir.ll', '--incremental')
            ir = (app / 'ir.ll').read_text()
            assert expected in ir and 'both' not in ir and 'browser-only' not in ir
            assert 'br i1 true' not in ir and 'br i1 false' not in ir
    for old, new, reason in [('Platform.isBrowser()', 'Platform.isBrowser(1)', 'no arguments'),
                             ('Platform.isServer()', 'Platform.unknown()', 'expected Platform'),
                             ('console.log("both")', 'let bad: string = 1', 'string')]:
        entry.write_text(program.replace(old, new))
        assert reason in cli(sdk, app, 'check', fail=True)
    # Imports and local bindings must not be confused with SDK predicates.
    (app / 'platform.nx').write_text('class Platform {}')
    entry.write_text(program.replace('@naxus/platform', './platform.nx'))
    assert 'Platform' in cli(sdk, app, 'check', fail=True)
    entry.write_text(program.replace('run() {', 'run() { let Platform = 0;'))
    cli(sdk, app, 'check', fail=True)
    print('Platform: browser, native, renderer, branch folding, type checks, shadowing OK', flush=True)


def render(sdk, root):
    app = root / 'web'
    shutil.copytree(ROUTING['EXAMPLES'] / 'browser-routing', app, ignore=ROUTING['IGNORE'])
    route = app / 'features/article/article-route.nx'
    base = route.read_text()
    route.write_text(MODE + base)
    cli(sdk, app, 'build')
    module = app / 'out/debug/main.mjs'
    csr = module.read_bytes()
    assert b'nxHydrate' not in csr and b'nxLayout' not in csr
    def mode(value):
        route.write_text(MODE + base.replace('params: ArticleParams', 'params: ArticleParams, render: ' + value))
    mode('RenderMode.Client')
    cli(sdk, app, 'build')
    assert module.read_bytes() == csr
    for value, reason in [('"server"', 'expected RenderMode'), ('RenderMode.Unknown', 'expected RenderMode'),
                          ('RenderMode.Server, render: RenderMode.Client', 'duplicate route render')]:
        mode(value)
        assert reason in cli(sdk, app, 'check', fail=True)
        assert reason in cli(sdk, app, 'build', fail=True)
        assert module.read_bytes() == csr
    mode('RenderMode.Server')
    valid = route.read_text()
    route.write_text(valid.replace(MODE, ''))
    assert 'expected RenderMode' in cli(sdk, app, 'check', fail=True)
    route.write_text(valid)
    component = route.with_name('article-component.nx')
    component.write_text(PLATFORM + component.read_text().replace('this.source = this.route.query("from");',
        'if (Platform.isServer()) { this.source = "server-only"; }'))
    template = route.with_name('article.html')
    template.write_text(template.read_text() + '<input [(value)]="source">')
    valid = template.read_text()
    template.write_text(valid + '@if (id > 0) { <span>detail</span> }')
    assert '<span>detail</span>' in cli(sdk, app, 'check', '--ssr-source')
    template.write_text(valid + '@if (id > 0) { <pre>detail</pre> }')
    error = cli(sdk, app, 'check', fail=True)
    assert 'article.html' in error and 'SSR prototype: unsupported element pre' in error, error
    template.write_text(valid)
    cli(sdk, app, 'build')
    js = module.read_bytes()
    cli(sdk, app, 'build', '--release')
    assert b'server-only' not in js and b'nxLayout' in js
    assert js == (app / 'out/release/main.mjs').read_bytes()
    cli(sdk, app, 'build', '--js-positions')
    assert module.read_bytes() == js
    src = cli(sdk, app, 'check', '--ssr-source')
    assert 'renderArticleRoute(' in src and 'renderHomeRoute(' not in src
    native = root / 'native'
    native.mkdir()
    (native / 'server-views.nx').write_text(src)
    (native / 'naxus.toml').write_text('name="render"\nversion="1"\n')
    (native / 'main.nx').write_text(PLATFORM + '''import { ServerViews } from './server-views.nx';
import { Process } from '@naxus/process/process';
class App {
  constructor(private views: ServerViews, private process: Process) {}
  run() {
    let values = this.process.args();
    if (Platform.isServer()) {
      for (let k = 0; k < values.length(); k = k + 1) {
        console.log(this.views.renderArticleRoute(9223372036854775807, values[k]));
      }
    }
    return 0.0;
  }
}''')
    cli(sdk, native, 'build', '--release')
    danger = '京&"<script>alert(1)</script>'
    pages = subprocess.check_output([native / 'out/release/render', danger, '大阪', ''], text=True).splitlines()
    assert len(pages) == 3, pages
    assert '&lt;script&gt;' in pages[0] and '&quot;' in pages[0] and '<script>' not in pages[0]
    assert '大阪' in pages[1] and '京' not in pages[1] and '大阪' not in pages[2]
    print('Routes: Client unchanged, Server generated and executed, int64, escaping, 3 requests OK', flush=True)
    return js, pages, danger


def browser(js, pages, danger, root):
    chrome = os.environ.get('CHROME', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    path = '/articles/9223372036854775807'
    with HTTPServer(('127.0.0.1', 0), ROUTING['Fixture']) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = pages[1]
            # Each case specifies the expected field value and node identities.
            cases = [
                ('escaped', pages[0], danger, True, True),
                ('edited', base, '東京', True, True),
                ('empty', pages[2], '', True, True),
                ('tag', base.replace('<h1>', '<h2>').replace('</h1>', '</h2>'), '大阪', True, False),
                ('missing', base.replace('<!--/nx-->', '', 1), '大阪', True, False),
                ('extra', base.replace('</router-outlet>', '<b></b></router-outlet>'), '大阪', True, False),
                ('shell', base.replace('</header>', '<b></b></header>'), '', False, False),
                ('stale', base.replace('data-nx-version="', 'data-nx-version="stale'), '', False, False),
                ('value', base.replace('<!--nx-->9223372036854775807', '<!--nx-->123'), '大阪', True, True),
            ]
            for name, html, expected, header, heading in cases:
                page = '<!doctype html><meta charset="utf-8"><div id="app">' + html + '</div>'
                server.files = {path: ('text/html', page.encode()), '/main.mjs': ('text/javascript', js)}
                url = f'http://127.0.0.1:{server.server_port}{path}'
                with ROUTING['tab'](chrome, root / f'chrome-{name}', url) as ev:
                    ROUTING['until'](lambda: ev('!!document.querySelector("input")'))
                    ev('window.header=document.querySelector("header");window.field=document.querySelector("input");'
                       'window.titleNode=document.querySelector("h1,h2");window.before=history.length;'
                       'window.ready=false;window.fail="";window.writes=0;'
                       'new MutationObserver(m=>writes+=m.length).observe(titleNode,{subtree:true,characterData:true})')
                    if name == 'edited':
                        ev('field.focus();field.value="東京";field.setSelectionRange(0,1)')
                    ev('import("/main.mjs").then(()=>ready=true).catch(e=>fail=String(e));0')
                    ROUTING['until'](lambda: ev('ready || fail'))
                    assert not ev('fail'), ev('fail')
                    assert ev('header===document.querySelector("header")') == header, name
                    assert ev('history.length===before')
                    assert ev('document.querySelector("h1").textContent') == '記事 9223372036854775807'
                    assert ev('titleNode.isConnected') == heading, name
                    assert ev('writes') == (1 if name == 'value' else 0), name
                    if name == 'edited':
                        assert ev('document.activeElement===field && field.selectionEnd===1')
                    assert ev('document.querySelector("p").textContent') == '参照元 ' + expected
                    assert ev('document.querySelector("input").value') == expected
                    ev('window.active=document.querySelector("input");active.value="更新";'
                       'active.dispatchEvent(new Event("input", {bubbles:true}))')
                    assert ev('document.querySelector("p").textContent') == '参照元 更新'
                    ev('window.old=document.querySelector("button");old.click()')
                    assert ev('location.pathname==="/" && !old.isConnected && history.length===before')
                    ev('document.querySelector("button").click();old.click()')
                    assert ev('location.pathname==="/articles/123" && document.querySelector("input").value===""')
            print('Chrome: DOM reuse, 0 redundant writes, early edit, empty binding, tag/missing/extra, shell, version, value repair, stale click OK')
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        predicates(sdk, root / 'probe')
        browser(*render(sdk, root), root)
