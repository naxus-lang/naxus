"""Product JSON Lines against a temporary app. Only the fixture drives the page."""
from contextlib import contextmanager
from http.server import HTTPServer
import json
import os
from pathlib import Path
from queue import Queue
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit

DEBUG = runpy.run_path(str(Path(__file__).with_name("test-debug.py")))
HMR = runpy.run_path(str(Path(__file__).with_name("test-hmr.py")))
ROUTING = HMR["ROUTING"]
ENV = dict(os.environ, PATH="/usr/bin:/bin")
SITE = ROUTING["EXAMPLES"] / "site"
DRIVER = """
<script>
addEventListener("load", async () => {
  const send = path => fetch("http://127.0.0.1:PORT/" + path);
  const edit = value => {
    const input = document.querySelector("input");
    input.value = value;
    input.dispatchEvent(new Event("input"));
  };
  const report = () => send("dom/" + document.querySelectorAll("li").length
      + "/" + document.querySelectorAll("h1").length);
  await report();
  for (;;) {
    const cmd = await (await send("next")).text();
    if (!cmd) { await new Promise(r => setTimeout(r, 15)); continue; }
    if (cmd === "reload") return location.reload();
    if (cmd === "about") document.links[1].click();
    if (cmd === "home") document.links[0].click();
    if (cmd === "first") edit("Store 一覧");
    if (cmd === "move") edit("一覧 Store");
    if (cmd === "none") edit("private-test-phrase");
    if (cmd === "gap") globalThis.__naxusComponent("999999 0 0 1 0 0 app");
    if (cmd === "repeat") for (let i=0; i<110; ++i) remount();
    if (cmd === "fail" || cmd === "cleanup") {
      window.fail = cmd;
      try { remount(); } catch (e) { await send("error/" + e.message); }
      window.fail = "";
    }
    if (cmd === "stop") stopBoth();
    await 0;
    await report();
  }
});
</script>
"""


@contextmanager
def session(sdk, app, enabled=True, trace=False, driver=DRIVER):
    with HTTPServer(("127.0.0.1", 0), DEBUG["Fixture"]) as page:
        page.commands, page.observed = Queue(), Queue()
        html = app / "index.html"
        html.write_text(html.read_text() + driver.replace("PORT", str(page.server_port)))
        thread = Thread(target=page.serve_forever, daemon=True)
        thread.start()
        args = [sdk / "bin/naxus", "debug", "--stdio", "--headless"]
        if trace:
            args.append("--trace-state")
        elif enabled:
            args.append("--components")
        with subprocess.Popen(args, cwd=app, env=ENV, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, bufsize=0) as proc:
            try:
                client = DEBUG["Client"](proc)
                ready = client.event("ready")
                yield client, page, urlsplit(ready["url"]).port
                client.call("quit")
                assert proc.wait(timeout=8) == 0
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=8)
                page.shutdown()
                thread.join()


def dom(page, expected, cmd=None):
    if cmd:
        page.commands.put(cmd.encode())
    actual = page.observed.get(timeout=10)
    assert actual == "/dom/" + expected, (actual, expected)


def tree(client, count, minimum=0, **params):
    def read():
        result = client.call("components", **params)
        assert result["complete"], result
        items = result["components"]
        if result["sequence"] < minimum or not all(c["state"] == "live" and c["type"] for c in items):
            return None
        if len(items) == count:
            return ({c["id"]: c for c in items},)
    return ROUTING["until"](read)[0]


def site(sdk, root):
    app = shutil.copytree(SITE, root / "site", ignore=ROUTING["IGNORE"])
    with session(sdk, app) as (c, page, port):
        dom(page, "6/1")
        DEBUG["parity"](sdk / "bin/naxus", app, ENV, port, routing=True)
        initial = tree(c, 5, generation=1, epoch=1)
        assert [(v["type"], v["parent"]) for v in initial.values()] == [
            ("AppComponent", None), ("AppearanceComponent", 1), ("HomeComponent", 1),
            ("SearchComponent", 3), ("ExamplesComponent", 3)]
        assert all(v["host"] == "app" for v in initial.values())
        dom(page, "2/1", "first")
        dom(page, "2/1", "move")
        assert tree(c, 5) == initial
        dom(page, "0/1", "about")
        assert list(tree(c, 3)) == [1, 2, 6]
        events = c.call("componentHistory", after=10, limit=8)["events"]
        assert [(r["instance"], r["event"]) for r in events] == [
            (3, "destroying"), (5, "destroying"), (5, "destroyed"), (4, "destroying"),
            (4, "destroyed"), (3, "destroyed"), (6, "creating"), (6, "created")], events
        # Stop inside a real onInit, before the component is attached to the DOM.
        c.call("break", file="features/search/search-component.nx", line=18)
        page.commands.put(b"home")
        stop = c.event("paused")["pauseId"]
        partial = c.call("components", pauseId=stop)
        assert partial["components"][-1]["state"] == "creating", partial
        assert c.call("componentHistory", pauseId=stop)["events"][-1]["instance"] == 8
        c.call("continue")
        dom(page, "6/1")
        c.call("components", pauseId=stop, error="stale-pause")
        c.call("clear", breakpoint=1)
        assert list(tree(c, 5)) == [1, 2, 7, 8, 9]
        c.call("componentHistory", limit=1001, error="invalid-limit")
        c.call("componentHistory", limit=0, error="invalid-limit")
        c.call("componentHistory", after=1000, error="invalid-cursor")
        page.commands.put(b"reload")
        assert c.event("ready")["generation"] == 1
        dom(page, "6/1")
        c.call("components", epoch=1, error="stale-epoch")
        tree(c, 5, epoch=2)
        file = app / "features/home/home.html"
        before = file.read_text()
        file.write_text(before.replace("ドキュメント", "{{missing}}"))
        c.event("buildFailed")
        tree(c, 5, generation=1, epoch=2)
        file.write_text(before.replace("ドキュメント", "記事"))
        assert c.event("ready")["generation"] == 2
        dom(page, "6/1")
        c.call("components", generation=1, error="stale-generation")
        tree(c, 5, generation=2, epoch=3)
        dom(page, "6/1", "gap")
        assert not c.call("components")["complete"]
    print("Parity, initial mount, route, paused creation, reload, build failure and gaps passed", flush=True)


def rows(sdk, root):
    app = shutil.copytree(SITE, root / "rows", ignore=ROUTING["IGNORE"])
    folder = app / "features/search"
    (folder / "badge.nx").write_text('@Component({selector:"app-badge", templateUrl:"./badge.html"}) class Badge {}')
    (folder / "badge.html").write_text("<span>row</span>")
    source = folder / "search-component.nx"
    source.write_text("import { Badge } from './badge.nx';\n" + source.read_text())
    template = folder / "search.html"
    template.write_text(template.read_text().replace("<li>", "<li><app-badge></app-badge>")
                        .replace("<ul>", "<app-badge></app-badge><ul>"))
    with session(sdk, app) as (c, page, _):
        dom(page, "6/1")
        original = tree(c, 12)
        badges = {k for k, v in original.items() if v["type"] == "Badge"}
        assert len(badges) == 7 and all(original[k]["parent"] == 4 for k in badges)
        dom(page, "2/1", "first")
        first = tree(c, 8)
        latest = c.call("components")["sequence"]
        dom(page, "2/1", "move")
        assert tree(c, 8) == first and c.call("components")["sequence"] == latest
        dom(page, "0/1", "none")
        assert not badges.intersection(tree(c, 5))
        dom(page, "2/1", "first")
        assert not badges.intersection(tree(c, 8))
        assert "private-test-phrase" not in json.dumps(c.call("componentHistory"))
    print("Siblings, nested branch, key moves, removal, re-addition and input isolation passed", flush=True)


def repeat(sdk, root):
    app = HMR["fixture"](root, "site")
    entry = app / "main.nx"
    entry.write_text(entry.read_text().replace("return 0.0;", 'this.ui.unmount("unused");'
                                               'this.ui.mount<AppComponent>("other");return 0.0;'))
    # This disposable copy exposes only the test operations and failure points.
    local = HMR["instrument"](sdk, root, """
window.remount = () => { nxUnmount("app"); nxMount("app"); };
window.stopBoth = () => { nxUnmount("app"); nxUnmount("other"); };
const createElement = nxElement;
nxElement = (parent, tag) => {
  if (window.fail === "fail" && tag === "input") throw Error("init");
  return createElement(parent, tag);
};
const mount = nxMount;
nxMount = id => {
  mount(id);
  nxRoots.get(id).off.push(() => {
    if (window.fail === "cleanup") { debugger; throw Error("dispose"); }
  });
};
""")
    with session(local, app) as (c, page, _):
        dom(page, "12/2")
        initial = tree(c, 10)
        other = {k: v for k, v in initial.items() if v["host"] == "other"}
        assert len(other) == 5
        dom(page, "0/2", "about")
        tree(c, 6)
        dom(page, "12/2", "home")
        other = {k: v for k, v in tree(c, 10).items() if v["host"] == "other"}
        latest = c.call("components")["sequence"]
        for i in range(2):
            dom(page, "12/2", "repeat")
            actual = tree(c, 10, latest + 2200 * (i + 1))
            assert {k: v for k, v in actual.items() if v["host"] == "other"} == other
        ring = c.call("componentHistory", after=0, limit=1000)
        assert ring["latest"] == latest + 4400
        assert ring["latest"] > 4096 and ring["lost"] == ring["latest"] - 4096
        assert len(ring["events"]) == 1000 and ring["events"][0]["seq"] == ring["oldest"]
        page.commands.put(b"cleanup")
        stop = c.event("paused")["pauseId"]
        pending = c.call("components", pauseId=stop)["components"]
        assert [(x["type"], x["state"]) for x in pending if x["host"] == "app"] == [("AppComponent", "destroying")]
        c.call("continue")
        assert page.observed.get(timeout=8) == "/error/dispose"
        dom(page, "6/1")
        assert tree(c, 5) == other
        assert c.call("componentHistory", after=ring["latest"])["events"][-1]["event"] == "destroyFailed"
        mark = c.call("components")["sequence"]
        page.commands.put(b"fail")
        assert page.observed.get(timeout=8) == "/error/init"
        dom(page, "6/1")
        assert tree(c, 5, mark + 16) == other
        log = c.call("componentHistory", after=ring["latest"])["events"]
        assert any(row["event"] == "createFailed" for row in log)
        dom(page, "0/0", "stop")
        assert tree(c, 0) == {}
    print("Two hosts, 220 remounts, bounded history, failed cleanup and init rollback passed", flush=True)


if __name__ == "__main__":
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        site(sdk, root)
        rows(sdk, root)
        repeat(sdk, root / "repeat")
        with session(sdk, shutil.copytree(SITE, root / "off", ignore=ROUTING["IGNORE"]), False) as (c, page, _):
            dom(page, "6/1")
            c.call("components", error="components-disabled")
            c.call("componentHistory", error="components-disabled")
        print("Opt-in isolation passed")
