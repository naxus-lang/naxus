"""Exercise live edits in Chrome. Instrument only disposable SDK copies."""
import argparse
import os
import shutil
import time
import json
from urllib.request import urlopen
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
from urllib.error import HTTPError

ROUTING = runpy.run_path(str(Path(__file__).with_name("test-routing.py")))
DEV = ROUTING["DEV"]
until = DEV["until"]
TOOL = Path(__file__).resolve().parents[3] / "tools/dev"


def literals(chrome, root):
    client = (TOOL / "browser/literals.js").read_text()
    cases = (TOOL / "tests/literals.js").read_text()
    with DEV["tab"](chrome, root / "literals", "about:blank", commands=True) as (evaluate, send):
        assert evaluate(client + "\n" + cases) is True
        evaluate("""
          const table = literalTable(), field = document.querySelector('input');
          const heading = document.body.appendChild(document.createElement('h1'));
          table.mount(heading, 0, 'before');
          const commits = [];
          field.addEventListener('compositionend', e => commits.push(e.data));
          field.focus();
          field.select();
        """)
        send("Input.imeSetComposition", text="にゅう", selectionStart=0, selectionEnd=3)
        assert evaluate("field.value") == "にゅう"
        evaluate("table.apply([[0, 'before', 'after']])")
        assert evaluate("[heading.textContent, field === document.activeElement, field.value, commits]") == [
            "after", True, "にゅう", []]
        send("Input.insertText", text="入力")
        assert evaluate("[field.value, commits]") == ["入力", ["入力"]]
    print("Chrome text definitions, two hosts, selection, IME, rollback and remount passed")


def fixture(root, kind):
    app = shutil.copytree(ROUTING["EXAMPLES"] / kind, root / "app", ignore=ROUTING["IGNORE"])
    page = app / "index.html"
    page.write_text(page.read_text().replace("<script", '<div id="other"></div><script', 1))
    return app


def instrument(sdk, root, probe):
    # Only this disposable SDK copy contains probes. test-site separately
    # verifies byte equality using the unmodified SDK and real dev server.
    local = shutil.copytree(sdk, root / "sdk")
    with (local / "runtime/js/nxMount.mjs").open("a") as file:
        file.write("\n" + probe + "\n")
    return local


def repeated(sdk, chrome, root):
    app = fixture(root, "site")
    main = app / "main.nx"
    main.write_text(main.read_text().replace("return 0.0;", 'this.ui.unmount("unused");'
                                             'this.ui.mount<AppComponent>("other");return 0.0;'))
    template = app / "features/home/home.html"
    text = template.read_text()
    probe = (app / "app/site.test.js").read_text() + """
const metrics = {dispatch:0, notify:0, added:0, removed:0};
const observe = nxOwnSubscription;
nxOwnSubscription = (c,entries,entry) => {
  observe(c,entries,entry);
  metrics.added++;
  c.off.push(()=>metrics.removed++);
  const send = entry.send;
  entry.send = value => {metrics.notify++;send(value)};
};
const makeStore = nxStore;
nxStore = (...args) => {
  const store = makeStore(...args), dispatch = store.dispatch;
  store.dispatch = (...params) => { metrics.dispatch++; return dispatch(...params); };
  return store;
};
Object.assign(window,{metrics,probe,edit,input,choose,theme,nxMount,nxUnmount});
"""
    local = instrument(sdk, root, probe)
    with ROUTING["serve"](local, app) as url, DEV["tab"](chrome, root / "profile", url, commands=True) as (ev, send):
        until(lambda: ev('document.querySelectorAll("h1").length') == 2)
        actual = ev('document.querySelector("script[type=module]").src')
        with urlopen(actual) as response:
            link = url + response.headers["SourceMap"]
        original_map = urlopen(link).read()
        assert json.loads(original_map)["file"] == "main.mjs"
        ev('edit("Store 一覧");theme();choose(3)')
        baseline = ev("probe()")
        assert baseline[1:] == [8, 0, 2, 2], baseline
        metrics = ev("metrics")
        assert metrics == dict(added=8, removed=0, dispatch=3, notify=7), metrics
        ev('window.first=input();window.row=document.querySelector("li");first.focus();first.select()')
        send("Input.imeSetComposition", text="とう", selectionStart=0, selectionEnd=2)
        for i in range(1, 101):
            title = f'記事 𠮷 "{i}"'
            template.write_text(text.replace("ドキュメント", title))
            until(lambda: ev('document.querySelector("script[data-applied]")?.dataset.applied') == str(i + 1))
            assert ev('[...document.querySelectorAll("h1")].map(h=>h.textContent)') == [title, title]
            assert ev('probe()') == baseline and ev("metrics") == metrics
        assert ev('Number(sessionStorage.loads)') == 1
        assert ev('input()===first && first.value==="とう" && first===document.activeElement && '
                  'document.querySelector("li")===row && document.querySelector("#other input").value===""')
        assert urlopen(link).read() == original_map
        send("Input.insertText", text="東京")
        assert ev("[metrics.dispatch, metrics.notify]") == [4, 8]
        ev('document.links[1].click()')
        assert ev("probe().slice(1)") == [4, 0, 2, 2]
        ev('first.dispatchEvent(new Event("input")); document.links[0].click()')
        assert ev('metrics.dispatch') == 4
        assert ev('document.querySelector("h1").textContent') == title
        assert ev('probe()') == baseline
        ev('for(let i=0;i<100;i++){nxUnmount("app");nxMount("app")}')
        assert ev('probe()') == baseline
        assert ev('document.querySelector("h1").textContent') == title
        ev('nxUnmount("app");nxUnmount("other")')
        assert ev('probe()') == [0, 0, 0, 0, 0]
        assert ev('metrics.added === metrics.removed')
        for i in range(101, 128):
            template.write_text(text.replace("ドキュメント", f"v{i}"))
            until(lambda: ev('document.querySelector("script[data-applied]")?.dataset.applied') == str(i + 1))
        assert ev('Number(sessionStorage.loads)') == 1
        assert urlopen(link).read() == original_map
        template.write_text(text.replace("ドキュメント", "v128"))
        until(lambda: ev('document.querySelector("h1")?.textContent') == "v128")
        assert ev('Number(sessionStorage.loads)') == 2
        try:
            urlopen(link)
        except HTTPError as error:
            assert error.code == 404
        else:
            raise AssertionError("expired map still accessible")
    print("100 live edits, two hosts, map expiry, IME, dispatch, subscriptions and disposal passed", flush=True)


def forms(sdk, chrome, root, linked):
    app = fixture(root, "browser-routing")
    ROUTING["prepare_lifecycle"](app, linked)
    local = instrument(sdk, root, ROUTING["BEFORE"] + ROUTING["AFTER"])
    with ROUTING["serve"](local, app) as url, DEV["tab"](chrome, root / "profile", url, commands=True) as (ev, send):
        until(lambda: ev('document.querySelectorAll("h1").length') == 2)
        ev('edit(document.querySelector("input"),"東京")')
        template = app / 'features/search/search.html'
        template.write_text(template.read_text().replace('都市名検索', '都市検索'))
        until(lambda: ev('document.querySelector("h1")?.textContent') == '都市検索')
        ev('window.total=document.querySelector("p[data-query]").nextElementSibling;'
           'window.writes=0;new MutationObserver(rs=>writes+=rs.length).observe(total,'
           '{subtree:true,characterData:true,childList:true});edit(document.querySelector("input"),"大阪")')
        assert ev('[writes,document.querySelector("li").textContent]') == [0, '大阪']
        ev('document.links[1].click();window.form=document.querySelector("form");'
           'form.querySelectorAll("button")[2].click();startIME()')
        baseline = ev("probe()")
        send("Input.imeSetComposition", text="とう", selectionStart=0, selectionEnd=2)
        template = app / 'features/profile/profile.html'
        template.write_text(template.read_text().replace('>保存</button>', '>確定</button>'))
        until(lambda: ev('document.querySelector("form button")?.textContent') == '確定')
        assert ev('probe()') == baseline
        assert ev('[Number(sessionStorage.loads),box.value,box===document.activeElement]') == [1, 'とう', True]
        send("Input.insertText", text="東京")
        ev('form.requestSubmit()')
        assert ev('probe()[6]') == 1
        assert ev('document.querySelector("#other input").value') == ('東京' if linked else '')
        ev('pendingExit();stopRouter()')
        assert ev('probe().slice(0,4)') == [0, 0, 0, 0]
        assert ev('probe()[6]') == 1
    print("Search B3=0, routed IME, stale form and one save, Store:", linked, flush=True)


def recovery(sdk, chrome, root):
    app = shutil.copytree(ROUTING["EXAMPLES"] / "site", root / "app", ignore=ROUTING["IGNORE"])
    file = app / "features/home/home.html"
    original = file.read_text()
    with ROUTING["serve"](sdk, app) as url, DEV["tab"](chrome, root / "profile", url + "/?keep=1") as ev:
        def wait(title, loads):
            until(lambda: ev('document.querySelector("h1")?.textContent') == title)
            assert ev('[Number(sessionStorage.loads),location.search]') == [loads, "?keep=1"]

        wait("ドキュメント", 1)
        script = ev('document.querySelector("script[type=module]").src')
        with urlopen(script) as response:
            assert response.read() == (app / "out/debug/main.mjs").read_bytes()
        ev('window.real=fetch;window.fetch=()=>Promise.reject(new Error("offline"))')
        time.sleep(.25)
        for i in [2, 3]:
            file.write_text(original.replace("ドキュメント", f"v{i}"))
            until(lambda: urlopen(url + "/__naxus/version").read() == str(i).encode())
        wait("ドキュメント", 1)
        ev('window.fetch=real;void 0')
        wait("v3", 2)
        # A partially applied update must never become the next base.
        ev('document.querySelector("h1").firstChild.data="foreign"')
        file.write_text(original.replace("ドキュメント", "v4"))
        wait("v4", 3)
        file.write_text(original.replace("ドキュメント", "v5"))
        wait("v5", 3)
        # Preserve reload semantics even for a source edit yielding identical JS.
        entry = app / "main.nx"
        entry.write_text(entry.read_text() + "\n")
        until(lambda: ev('Number(sessionStorage.loads)') == 4)
        wait("v5", 4)
        search = app / "features/search/search.html"
        search.write_text(search.read_text().replace('role="status"', 'role="note"'))
        until(lambda: ev('document.querySelector("p[role=note]") !== null'))
        wait("v5", 5)
        assert urlopen(url + "/__naxus/version").read() == b"7"
    with ROUTING["serve"](sdk, app, debugger=True) as url:
        html = urlopen(url).read()
        assert b"/__naxus/reload.js" in html and b"/__naxus/hmr.js" not in html
    print("Skipped generations, DOM mismatch, recovery, .nx and attribute reloads, debug isolation passed", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--chrome", default=os.environ.get("CHROME") or
                        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    args = parser.parse_args()
    sdk = args.sdk.resolve()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        literals(args.chrome, root)
        recovery(sdk, args.chrome, root / "recovery")
        repeated(sdk, args.chrome, root / "site")
        for linked in (True, False):
            forms(sdk, args.chrome, root / str(linked), linked)
