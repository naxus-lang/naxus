"""Check typed screen edges and real same-document history in a fresh Chrome profile."""
import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import HTTPServer
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import time
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit

from js_browser import cli

DEV = runpy.run_path(str(Path(__file__).with_name('test-dev.py')))
Fixture = runpy.run_path(str(Path(__file__).with_name('test-browser.py')))['Fixture']
tab, until = DEV['tab'], DEV['until']
EXAMPLES = Path(__file__).resolve().parents[2] / 'examples'
IGNORE = shutil.ignore_patterns('.naxus', 'out')


def diagnostics(sdk, app):
    shell = app / 'app/app.html'
    profile = app / 'features/profile/profile-route.nx'
    home = app / 'features/home/home-component.nx'
    article = app / 'features/article/article-route.nx'
    table = app / 'app/app-routes.nx'
    outlet = '<router-outlet></router-outlet>'
    extra = profile.parent / 'extra.nx'
    extra.write_text('struct Extra { slug: string; }')
    cases = [
        (profile, '@Route({ path: "/account/profile" })',
         "import { Extra } from './extra.nx';\n" + '@Route({path:"/articles/:slug", params:Extra})', 'ambiguous route'),
        (profile.parent / 'profile-component.nx', 'name: string = "";', '@Input({required:true}) name: string;',
         'missing required route input'),
        (article.parent / 'article-component.nx', 'ActivatedRoute<ArticleRoute>', 'ActivatedRoute<HomeRoute>',
         'expected ActivatedRoute'),
        (home, 'navigate<ArticleRoute>', 'navigate', 'expected route type'),
        (shell, '="HomeRoute"', '="HomeRoute" [routerParams]="1"', 'unexpected routerParams'),
        (shell, '="ProfileRoute"', '="Missing"', 'route is not registered'),
        (shell, outlet, outlet * 2, 'duplicate router-outlet'),
        (shell, outlet, '@if (true) {' + outlet + '}', 'expected fixed'),
        (shell, outlet, '', 'missing router-outlet'),
        (shell, outlet, '<router-outlet>x</router-outlet>', 'expected empty'),
        (shell, '[routerLink]', 'href="/" [routerLink]', 'conflicts with href'),
        (profile, '/account/profile', '/', 'duplicate route'),
        (profile, '/account/profile', '/out/script', 'reserved route'),
        (article, ':id', ':other', 'mismatched route parameters'),
        (table, ': ArticleComponent', ': ArticleRoute', 'expected imported component'),
        (table, 'notFound: NotFoundComponent', 'notFound: HomeRoute', 'expected imported component'),
        (home, 'navigate<ArticleRoute>', 'navigate<Missing>', 'route is not registered'),
        (home, 'new ArticleParams { id: 123 }', '', 'expected ArticleParams'),
        (home, 'new ArticleParams { id: 123 }', '1', 'expected ArticleParams'),
    ]
    cli(sdk, app, 'build')
    js = app / 'out/debug/main.mjs'
    saved = js.read_bytes()
    for file, old, new, reason in cases:
        valid = file.read_text()
        assert old in valid
        file.write_text(valid.replace(old, new, 1))
        message = cli(sdk, app, 'check', fail=True)
        assert cli(sdk, app, 'build', fail=True) == message and js.read_bytes() == saved
        assert reason in message, (file, reason, message)
        location, line, col = message.splitlines()[:3]
        assert Path(location).is_file() and int(line) > 0 and int(col) > 0, message
        file.write_text(valid)
    overlay = app / 'overlay'
    for binary in ('naxus', 'naxus-editor'):
        for valid in (True, False, True):
            overlay.write_text(shell.read_text().replace('ProfileRoute', 'ProfileRoute' if valid else 'Unknown'))
            p = subprocess.run([sdk / 'bin' / binary, 'editor', app / 'app/app-component.nx',
                                'diagnostics', '0', shell, overlay], cwd=app, capture_output=True, text=True, timeout=10)
            assert p.returncode == int(not valid), p
            if not valid:
                assert f'{shell}\n4\n22\nroute is not registered' in p.stdout, p.stdout
    print(len(cases), 'paired failures and editor recovery passed', flush=True)


@contextmanager
def serve(sdk, app, *, debugger=False):
    log = app.parent / 'dev.log'
    with log.open('w') as output:
        command = [sdk / 'bin/naxus-dev', '--debugger'] if debugger else [sdk / 'bin/naxus', 'debug']
        proc = subprocess.Popen([*command, '--port', '0'], cwd=app,
                                env=dict(os.environ, PATH='/usr/bin:/bin'), stdout=output, stderr=subprocess.STDOUT)
    try:
        until(lambda: 'Reload 1' in log.read_text() or 'failed' in log.read_text() or proc.poll() is not None)
        assert 'Reload 1' in log.read_text(), log.read_text()
        url = log.read_text().splitlines()[0].rstrip('/')
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def history(sdk, chrome, app):
    cli(sdk, app, 'build', '--release')
    js = (app / 'out/release/main.mjs').read_bytes()
    assert js == (app / 'out/debug/main.mjs').read_bytes()
    with serve(sdk, app) as url:
        def get(path, status=200, mime='text/html', accept='text/html'):
            conn = HTTPConnection('127.0.0.1', urlsplit(url).port, timeout=4)
            conn.request('GET', path, headers={'Accept': accept})
            res = conn.getresponse()
            data = res.read()
            conn.close()
            assert res.status == status and res.getheader('Content-Type').startswith(mime), (path, res.status, data[:150])
            return res, data

        for path in ('/', '/?q=a', '/index.html', '/account/profile/', '/articles/123?from=x',
                     '/articles/-9223372036854775808', '/articles/9223372036854775807'):
            assert b'/out/debug/main.mjs' in get(path)[1]
        for path in ('/missing', '/articles/bad', '/articles/9223372036854775808'):
            assert b'/out/debug/main.mjs' in get(path, 404)[1]
        for path in ('/missing.js', '/missing.css', '/missing.png', '/missing.map', '/out/unknown',
                     '/__naxus/notfound', '/__naxus/0/main.mjs.map', '/main.nx', '/%2e%2e/main.nx'):
            get(path, 404, 'text/plain')
        get('/missing', 404, 'text/plain', '*/*')
        res, body = get('/out/debug/main.mjs?v=1', 200, 'text/javascript')
        assert body == js and b'/__naxus/' not in js and b'sourceMappingURL' not in js
        assert json.loads(get(res.getheader('SourceMap'), 200, 'application/json')[1])['file'] == 'main.mjs'
        with tab(chrome, app.parent / 'history', url + '/', commands=True) as (ev, send):
            def screen(path, text):
                until(lambda: ev('[location.pathname+location.search, document.querySelector("h1")?.textContent]') == [path, text])
            screen('/', 'ホーム')
            initial = ev('window.header=document.querySelector("header");history.length')
            ev('window.links=document.links; links[1].click()')
            screen('/account/profile', 'プロフィール')
            assert ev('document.activeElement.localName') == 'router-outlet'
            assert ev('window.field=document.querySelector("input"); links[1].click();field.isConnected')
            assert ev('history.length') == initial + 1
            for mod in ('ctrlKey:true', 'metaKey:true', 'altKey:true', 'shiftKey:true', 'button:1'):
                assert ev('''(() => {let prevented; const a=links[0];
                a.addEventListener("click",e=>{prevented=e.defaultPrevented;e.preventDefault()},{once:true});
                a.dispatchEvent(new MouseEvent("click",{cancelable:true,'''+mod+'''}));return prevented})()''') is False
            for attr, value in [('target', '_blank'), ('download', 'page')]:
                assert ev(f"""(() => {{
                  const a=links[0];a.setAttribute("{attr}","{value}");
                  let intercepted;
                  a.addEventListener("click", e=>{{intercepted=e.defaultPrevented;e.preventDefault()}}, {{once:true}});
                  a.click();a.removeAttribute("{attr}");return intercepted;
                }})()""") is False
            ev('links[0].addEventListener("click",e=>e.preventDefault(),{capture:true,once:true});links[0].click()')
            screen('/account/profile', 'プロフィール')
            ev('history.back()')
            screen('/', 'ホーム')
            ev('history.forward()')
            screen('/account/profile', 'プロフィール')
            assert ev('!field.isConnected && header===document.querySelector("header") && sessionStorage.loads==="1"')
            ev('links[0].click();document.querySelector("button").click()')
            screen('/articles/123', '記事 123')
            length = ev('history.length')
            assert length == initial + 3
            ev('document.querySelector("button").click()')
            screen('/', 'ホーム')
            assert ev('history.length') == length
            send('Page.navigate', url=url + '/articles/45?from=Tokyo')
            screen('/articles/45?from=Tokyo', '記事 45')
            assert ev('document.querySelector("p").textContent') == '参照元 Tokyo'
            send('Page.reload')
            until(lambda: ev('sessionStorage.loads') == '3')
            screen('/articles/45?from=Tokyo', '記事 45')
            send('Page.navigate', url=url + '/missing')
            screen('/missing', 'ページが見つかりません')
            ev('document.links[0].click()')
            screen('/', 'ホーム')
            ev('history.back()')
            screen('/missing', 'ページが見つかりません')
            route = app / 'features/profile/profile-route.nx'
            route.write_text(route.read_text().replace('/account/profile', '/profile/new'))
            until(lambda: ev('document.links[1]?.pathname') == '/profile/new')
            screen('/missing', 'ページが見つかりません')
            get('/account/profile', 404)
            get('/profile/new')
            route.write_text(route.read_text().replace('/profile/new', '/account/profile'))
    print('History, direct paths, 404, reload, JS equality and Source Map passed', flush=True)



# Append probes only to the in-memory fixture. The served product above is unmodified.
BEFORE = """
let countListeners = 0, subscribed = 0, made = 0, lost = 0, saves = 0;
const addListener = EventTarget.prototype.addEventListener;
const rmListener = EventTarget.prototype.removeEventListener;
EventTarget.prototype.addEventListener = function(...args) {
  countListeners++;
  return addListener.apply(this,args);
};
EventTarget.prototype.removeEventListener = function(...args) {
  countListeners--;
  return rmListener.apply(this,args);
};
const own = nxOwnSubscription;
nxOwnSubscription = (c, entries, entry) => {
  own(c,entries,entry);
  subscribed++;
  c.off.push(()=>subscribed--);
};
const group = nxGroup;
nxGroup = (v,node,model,save) => group(v,node,model,value=>{saves++;save(value)});
const create = nxCreate;
nxCreate = slot => {
  create(slot);
  if (nxOutlets.has(slot)) {
    made++;
    const destroy = slot.current.destroy;
    slot.current.destroy = c => {lost++;destroy?.(c)};
  }
};
"""

AFTER = """
window.cityParams = id => nxMatch("/cities/osaka/" + id).params;
window.probe = () => [countListeners,subscribed,nxPending.size,nxOutlets.size,made,lost,saves];
window.stopRouter = () => {nxUnmount("app");nxUnmount("other")};
window.edit = (node,value) => {node.value=value;node.dispatchEvent(new Event("input"))};
window.startIME = () => {
  window.old = document.querySelector("form");
  window.box = old.elements[0];
  box.focus();box.select();
};
window.pendingExit = () => {
  nxInvalidate([...nxOutlets][0].current);
  if (!nxPending.size) throw Error("no pending update");
  document.links[0].click();
  box.dispatchEvent(new CompositionEvent("compositionend",{data:"stale"}));
  edit(box,"stale");
  old.dispatchEvent(new Event("submit"));
};
window.repeat = n => {
  for(let i=0;i<n;i++) {
    document.links[1].click();
    document.links[0].click();
  }
};
"""


def prepare_lifecycle(app, linked):
    profile = app / 'features/profile'
    shutil.copytree(EXAMPLES / 'forms/features/profile', profile, dirs_exist_ok=True, ignore=IGNORE)
    if not linked:
        source = profile / 'profile-component.nx'
        source.write_text(''.join(line for line in source.read_text().splitlines(True)
                                  if 'Store' not in line and 'ProfileState' not in line))
        html = profile / 'profile.html'
        html.write_text(html.read_text().replace(' [storeForm]="ProfileState.editForm"', ''))
    search = app / 'features/search'
    shutil.copytree(EXAMPLES / 'store/features/search', search, dirs_exist_ok=True, ignore=IGNORE)
    route = app / 'features/article/article-route.nx'
    route.write_text("""import { Route } from '@naxus/router/route';
import { City } from '../search/city.nx';
@Route({path: "/cities/:name/:id", params: City})
class ArticleRoute {}
""")
    article = app / 'features/article/article-component.nx'
    article.write_text(article.read_text().replace("import { ArticleParams } from './article-params.nx';",
                                                  "import { City } from '../search/city.nx';")
                       .replace('id: i64 = 0;', 'id: int = 0;')  # City.id is int.
                       .replace('this.route.query("from")', 'this.route.params.name'))
    table = app / 'app/app-routes.nx'
    table.write_text(table.read_text().replace('HomeComponent', 'SearchComponent')
                     .replace('home/home-component', 'search/search-component'))
    src = search / 'search-component.nx'
    src.write_text("import { ArticleRoute } from '../article/article-route.nx';\n" + src.read_text())
    html = search / 'search.html'
    html.write_text(html.read_text().replace('{{ city.name }}',
                    '<a [routerLink]="ArticleRoute" [routerParams]="city">{{ city.name }}</a>'))
    entry = app / 'main.nx'
    entry.write_text(entry.read_text().replace('return 0.0;', 'this.ui.unmount("unused"); this.ui.mount<AppComponent>("other"); return 0.0;'))


def lifecycle(sdk, chrome, app, linked):
    prepare_lifecycle(app, linked)
    cli(sdk, app, 'build', '--release')
    if linked:
        with serve(sdk, app) as base:
            cases = [('%E5%A4%A7%E9%98%AA', 200), ('a%2Eb', 200), ('%2F', 404),
                     ('%00', 404), ('%ED%A0%80', 404), ('%F0%90', 404), ('%zz', 404)]
            routes = [(f'/cities/{name}/3', status) for name, status in cases]
            routes.extend((f'/cities/osaka/{value}', status) for value, status in
                          [(-2147483648, 200), (2147483647, 200), (-2147483649, 404), (2147483648, 404)])
            for path, status in routes:
                c = HTTPConnection('127.0.0.1', urlsplit(base).port, timeout=4)
                c.request('GET', path, headers={'Accept': 'text/html'})
                response = c.getresponse()
                assert response.status == status and b'/out/debug/main.mjs' in response.read(), path
                c.close()
    js = (app / 'out/release/main.mjs').read_text()
    page = (app / 'index.html').read_text().replace('<script', '<div id="other"></div><script')
    with HTTPServer(('127.0.0.1', 0), Fixture) as server:
        server.files = {'/': ('text/html', page.encode()), '/out/debug/main.mjs':
                        ('text/javascript', (BEFORE + js + AFTER).encode())}
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/'
            with tab(chrome, app.parent / 'lifetime', url, commands=True) as (ev, send):
                until(lambda: ev('!!window.probe'))
                for value in (-2147483648, 2147483647):
                    assert ev(f'cityParams("{value}")') == [value, 'osaka']
                for value in (-2147483649, 2147483648):
                    assert ev(f'cityParams("{value}")') == []
                initial = ev('probe()')
                assert initial[1:6] == [8, 0, 2, 2, 0], initial
                ev('edit(document.querySelector("input"),"東京")')
                assert ev('document.querySelector("#other input").value') == ''
                ev('window.total=document.querySelector("p[data-query]").nextElementSibling;'
                   'window.observer=new MutationObserver(records=>window.writes+=records.length);'
                   'window.writes=0;observer.observe(total,{subtree:true,characterData:true,childList:true});'
                   'edit(document.querySelector("input"),"大阪")')
                assert ev('[writes,document.querySelector("li").textContent]') == [0, '大阪']
                ev('document.querySelector("li a").click()')
                assert ev('[decodeURI(location.pathname),document.querySelector("h1").textContent,'
                          'document.querySelector("p").textContent]') == ['/cities/大阪/3', '記事 3', '参照元 大阪']
                assert ev('probe().slice(1,3)') == [0, 0]
                ev('document.links[1].click();window.form=document.querySelector("form");'
                   'form.querySelectorAll("button")[2].click();form.requestSubmit()')
                assert ev('probe()[6]') == 1
                assert ev('document.querySelector("#other input").value') == ('東京' if linked else '')
                ev('startIME()')
                send('Input.imeSetComposition', text='とう', selectionStart=0, selectionEnd=2)
                assert ev('box.value') == 'とう', ev('box.value')
                ev('old.requestSubmit();pendingExit()')
                assert ev('[old.isConnected,!!old.nxGroup,probe()[6]]') == [False, False, 1]
                assert ev('document.querySelector("input").value') == ''
                ev('document.links[1].click()')
                assert ev('document.querySelector("input").value') == ('東京' if linked else '')
                assert ev('document.querySelector("form").nxGroup.dirty') is False
                ev('document.links[0].click();repeat(50)')
                # Stay below the browser history mutation rate limit.
                time.sleep(10.2)
                ev('repeat(50)')
                counts = ev('probe()')
                assert counts[:4] == initial[:4] and counts[4:] == [412, 410, 1], counts
                ev('stopRouter()')
                assert ev('probe().slice(0,4)') == [0, 0, 0, 0]
                assert ev('probe()[4]===probe()[5]')
                print('Routed IME, saved once, stale events, 2 roots, 100 cycles, B3=0, Store:', linked, counts, flush=True)
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    parser.add_argument('--chrome', default=os.environ.get('CHROME') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    opts = parser.parse_args()
    sdk = opts.sdk.resolve()
    with TemporaryDirectory() as tmp:
        app = Path(tmp).resolve() / 'app'
        shutil.copytree(EXAMPLES / 'browser-routing', app, ignore=IGNORE)
        diagnostics(sdk, app)
        history(sdk, opts.chrome, app)
        for linked in (True, False):
            folder = app.parent / str(linked)
            shutil.copytree(EXAMPLES / 'browser-routing', folder, ignore=IGNORE)
            lifecycle(sdk, opts.chrome, folder, linked)
