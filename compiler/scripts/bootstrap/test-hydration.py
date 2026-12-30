"""Compare a static article, immediate search and an independently attached form in Chrome."""
import argparse
from contextlib import contextmanager
from http.server import HTTPServer
from pathlib import Path
import os
import re
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread

from js_browser import cli
from sdk_baseline import preflight

ROUTING = runpy.run_path(str(Path(__file__).with_name("test-routing.py")))
FIXTURE = Path(__file__).parent / "fixtures/hydration"
PATH = "/articles/123"
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
until = ROUTING["until"]


def check_versions(sdk, web):
    home = web / "features/home"
    route = home / "home-route.nx"
    template = home / "home.html"
    original, markup = route.read_text(), template.read_text()
    article = cli(sdk, web, "check", "--ssr-source")
    route.write_text("import { RenderMode } from '@naxus/router/render-mode';\n" +
                     original.replace('path: "/"', 'path: "/", render: RenderMode.Server'))

    def versions():
        source = cli(sdk, web, "check", "--ssr-source")
        cli(sdk, web, "build")
        js = (web / "out/debug/main.mjs").read_text()
        table = next(line for line in js.splitlines() if line.startswith("const nxServerRoutes="))
        pairs = re.findall(r'data-nx-route="(\d+)"[^>]*data-nx-version="([^"]+)"', source)
        assert len(pairs) == len(dict(pairs)) == 2
        assert pairs == re.findall(r'\[(\d+),"([^"]+)"\]', table), table
        return dict(pairs)

    first = versions()
    article_id, = re.findall(r'data-nx-route="(\d+)"', article)
    assert versions() == first
    template.write_text(markup.replace("ホーム", "新しいホーム"))
    changed = versions()
    assert first.keys() == changed.keys()
    assert first[article_id] == changed[article_id]
    assert first != changed
    template.write_text(markup)
    route.write_text(original)


def compile_example(sdk, root, linked):
    web, native = root / "web", root / "native"
    shutil.copytree(ROUTING["EXAMPLES"] / "browser-routing", web, ignore=ROUTING["IGNORE"])
    article = web / "features/article"
    shutil.copytree(FIXTURE / "article", article, dirs_exist_ok=True)
    if not linked:
        for name in ("article-component.nx", "comments-component.nx"):
            src = article / name
            src.write_text("".join(line for line in src.read_text().splitlines(True)
                                   if "Store" not in line and "CommentState" not in line and "dispatch" not in line))
        html = article / "comments.html"
        html.write_text(html.read_text().replace(' [storeForm]="CommentState.draft"', ''))
    route = article / "article-route.nx"
    route.write_text("import { RenderMode } from '@naxus/router/render-mode';\n" +
                     route.read_text().replace("params: ArticleParams", "params: ArticleParams, render: RenderMode.Server"))
    if linked:
        check_versions(sdk, web)
    cli(sdk, web, "build")
    js = (web / "out/debug/main.mjs").read_bytes()
    cli(sdk, web, "build", "--release")
    assert (web / "out/release/main.mjs").read_bytes() == js
    cli(sdk, web, "build", "--js-positions")
    assert (web / "out/debug/main.mjs").read_bytes() == js
    if linked:
        article_html = article / "article.html"
        original = article_html.read_text()
        article_html.write_text(original + "<app-comments></app-comments>")
        twice = cli(sdk, web, "check", "--ssr-source")
        assert twice.count("<app-comments") == 2
        assert twice.count("_saved: string") == 2
        # Check actual generated HTML in both profiles. The second occurrence
        # used to fail at article.html:7:2 with a 12-character diagnostic.
        sibling = root / "sibling"
        sibling.mkdir()
        (sibling / "naxus.toml").write_text('name="twice"\nversion="1"\n')
        (sibling / "server-views.nx").write_text(twice)
        (sibling / "main.nx").write_text("""import { ServerViews } from './server-views.nx';
class App {
  constructor(private views: ServerViews) {}
  run() {
    console.log(this.views.renderArticleRoute("東京", "左<&", "右"));
    return 0.0;
  }
}""")
        results = []
        for profile, flags in (("debug", []), ("release", ["--release"])):
            cli(sdk, sibling, "build", *flags)
            html = subprocess.check_output([sibling / "out" / profile / "twice"], text=True)
            assert html.count("<app-comments") == 2 and html.count("</app-comments>") == 2
            first, second = html.split("<app-comments")[1:]
            assert "左&lt;&amp;" in first and "右" not in first
            assert "右" in second and "左" not in second
            results.append(html)
        assert results[0] == results[1]
        for broken, diagnostic in (
            (original + "<pre></pre>", "unsupported element pre"),
            (original.replace("<input ", '<input type="password" '), "unsupported fixed type"),
        ):
            article_html.write_text(broken)
            error = cli(sdk, web, "check", fail=True)
            assert "article.html" in error and diagnostic in error, error
            assert diagnostic in cli(sdk, web, "build", fail=True)
            assert (web / "out/debug/main.mjs").read_bytes() == js
        article_html.write_text(original)
    shutil.copytree(FIXTURE / "server", native)
    (native / "server-views.nx").write_text(cli(sdk, web, "check", "--ssr-source"))
    cli(sdk, native, "build", "--release")
    binary = native / "out/release/render"
    inner, osaka, tokyo, next_request, empty = subprocess.check_output([binary], text=True).splitlines()
    assert inner == next_request == '0'
    assert "大阪" in osaka.split("</template>")[0] and "東京" not in osaka.split("</template>")[0]
    assert "東京" in tokyo.split("</template>")[0] and "大阪" not in tokyo.split("</template>")[0]
    assert all(city not in empty.split("</template>")[0] for city in ("大阪", "東京"))
    route.write_text(route.read_text().replace("RenderMode.Server", "RenderMode.Client"))
    cli(sdk, web, "build", "--release")
    csr = (web / "out/release/main.mjs").read_bytes()
    assert b"nxChildWhenVisible" not in csr
    assert b"const nxServerRoutes=" not in csr
    return js, csr, empty, binary


@contextmanager
def serve():
    with HTTPServer(("127.0.0.1", 0), ROUTING["Fixture"]) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, f"http://127.0.0.1:{server.server_port}{PATH}"
        finally:
            server.shutdown()
            thread.join()


def publish(server, html, js):
    page = ('<!doctype html><meta charset="utf-8"><style>article{min-height:180vh}'
            'app-comments{display:block}</style><div id="app">' + html + '</div>')
    server.files = {PATH: ("text/html", page.encode()), "/main.mjs": ("text/javascript", js)}


def load(ev):
    ev('window.done=false;window.failed="";import("/main.mjs").then(()=>done=true).catch(e=>failed=String(e));0')
    until(lambda: ev("done || failed"))
    assert not ev("failed"), ev("failed")


def scenario(root, linked, js, html):
    before = ROUTING["BEFORE"]
    if not linked:
        before = before[:before.index("const own")] + before[before.index("const group"):]
    after = ROUTING["AFTER"].split("window.stopRouter")[0] + """
    window.stop = () => {nxDestroy(nxRoots.get("app"));nxRoots.delete("app")};
    """
    instrumented = (before + js.decode() + after).encode()
    with serve() as (server, url):
        for case in ("visible", "first", "submit", "composition", "early-ime", "input", "leave", "repair", "eager"):
            page = html if case != "repair" else html.replace("</form>", "<b></b></form>")
            publish(server, page, instrumented)
            with ROUTING["tab"](CHROME, root / case, url, commands=True) as (ev, send):
                until(lambda: ev('!!document.querySelector("form")'))
                ev("""
                window.find = s => document.querySelector(s);
                window.articleNode = find("article");
                window.search = find("input");
                window.box = find("form input");
                window.original = find("form");
                window.liveForm = () => !!find("form")?.nxGroup;
                window.saved = () => find("app-comments p").textContent;
                window.observers = 0;
                window.NativeObserver = IntersectionObserver;
                window.IntersectionObserver = class extends NativeObserver {
                  constructor(cb) { super(cb); window.late = () => cb([{isIntersecting:true}]); }
                  observe(n) { observers++; super.observe(n); }
                  disconnect() { observers--; super.disconnect(); }
                };
                """)
                assert not ev("liveForm()")
                if case == "eager":
                    ev("window.IntersectionObserver=undefined")
                if case in ("first", "submit", "repair"):
                    # No module yet. An ordinary submission must not navigate or save.
                    ev('box.value="東京";original.requestSubmit()')
                ev('search.value="大阪";search.focus();search.setSelectionRange(0,1)')
                if case == "early-ime":
                    ev("box.focus()")
                    send("Input.imeSetComposition", text="とう", selectionStart=0, selectionEnd=2)
                load(ev)
                assert ev('articleNode===find("article") && search.selectionEnd===1')
                if case != "early-ime":
                    assert ev("search===document.activeElement")
                assert ev('find("p").textContent') == '検索語 大阪'
                assert ev("liveForm()") == (case == "eager"), case
                assert ev("observers") == int(case not in ("eager", "early-ime"))
                assert ev("probe()[1]") == int(linked and case == "eager")
                assert ev("probe()[6]") == 0
                ev('search.value="京都";search.dispatchEvent(new Event("input"));find("button").click()')
                assert ev('find("p").textContent') == '検索語 京都'
                if case == "leave":
                    ev('document.links[0].click();late();original.dispatchEvent(new Event("submit"));box.focus()')
                    assert ev('!liveForm() && !box.isConnected && !observers && !probe()[1] && !probe()[6]')
                    ev('find("button").click()')
                    assert ev("liveForm() && !observers")
                    assert ev('find("form input").value') == ("下書き" if linked else "")
                elif case in ("visible", "eager"):
                    ev('find("app-comments").scrollIntoView()')
                    until(lambda: ev("liveForm()"))
                    assert ev('box.value') == ("下書き" if linked else "")
                    assert ev('box===find("form input")')
                elif case == "early-ime":
                    ev("original.requestSubmit()")
                    assert ev('box.value==="とう" && !liveForm() && probe()[6]===0')
                    send("Input.insertText", text="東京")
                    until(lambda: ev("liveForm()"))
                    ev("original.requestSubmit()")
                    assert ev("probe()[6]") == 1
                    assert ev("saved()") == "保存済み 東京", ev("saved()")
                elif case == "input":
                    ev('box.value="入力";box.dispatchEvent(new Event("input",{bubbles:true}));original.requestSubmit()')
                    assert ev("probe()[6]") == 1
                    assert ev("saved()") == "保存済み 入力"
                elif case == "composition":
                    ev("box.focus();box.select()")
                    assert ev("liveForm()")
                    send("Input.imeSetComposition", text="とう", selectionStart=0, selectionEnd=2)
                    ev('original.requestSubmit()')
                    assert ev("probe()[6]") == 0
                    send("Input.insertText", text="東京")
                    ev("original.requestSubmit()")
                    assert ev("probe()[6]") == 1
                    assert ev("saved()") == "保存済み 東京", ev("saved()")
                else:
                    ev('original.requestSubmit()' if case == "submit" else 'find("form button").click()')
                    assert ev("probe()[6]") == 1, (case, ev("probe()"))
                    assert ev('saved()') == '保存済み 東京', (case, ev("saved()"))
                    assert ev('original===find("form")') == (case != "repair")
                    assert ev('articleNode===find("article") && search===find("input")')
                assert ev("liveForm() && !observers")
                assert ev("probe()[1]") == int(linked)
                if case in ("visible", "repair"):
                    # Exercise both the claimed input and its replacement after repair.
                    ev('window.model=find("form").nxGroup;window.field=model.controls[0];'
                       'window.committed=field.value;window.savesBefore=probe()[6];'
                       'model.disable();field.enable();find("form").requestSubmit()')
                    assert ev('field.disabled && find("form input").disabled && probe()[6]===savesBefore')
                    ev('field.disable();model.enable()')
                    assert ev('field.disabled && find("form input").disabled && !model.failures')
                    assert ev('field.value===committed && find("form input").value===committed')
                ev('window.prior=find("form");window.stale=find("form input");window.n=probe()[6];'
                   'stale.value="変更";stale.dispatchEvent(new Event("input"));stop();'
                   'prior.dispatchEvent(new Event("submit"));window.late?.()')
                if case in ("visible", "repair"):
                    assert ev('field.disabled && !field.paint && !field.composing && !stale.disabled')
                    assert ev('field.value===committed')
                assert ev('probe().slice(0,4)') == [0, 0, 0, 0], (case, ev("probe()"))
                assert ev("!observers && !prior.nxGroup && probe()[6]===n")
            print(case, "Store", linked, "OK", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--build-only", action="store_true", help="check SSR and JS outputs without Chrome")
    args = parser.parse_args()
    preflight(args.sdk.resolve(), run_js=False)
    with TemporaryDirectory() as folder:
        for linked in (True, False):
            root = Path(folder).resolve() / str(linked)
            js, csr, html, _ = compile_example(args.sdk.resolve(), root, linked)
            print("Scoped Native rendering OK; bytes", len(js), len(csr), len(html.encode()), flush=True)
            if not args.build_only:
                scenario(root, linked, js, html)


if __name__ == "__main__":
    main()
