"""Check nested outlets through the SDK, a Native application and Chrome."""
from pathlib import Path
import runpy
import signal
import sys
from tempfile import TemporaryDirectory
import time

import route_guards
from js_browser import cli, PROFILES
from nested_server import (check_responses, dynamic_parent_child, payload,
                           prepare_registered_routing as prepare, reads, server)

HERE = Path(__file__).resolve().parent
UI = runpy.run_path(str(HERE / "test-ui-roles.py"))
INSTANCES = runpy.run_path(str(HERE / "test-component-instances.py"))
until = INSTANCES["until"]


def diagnostics(sdk, app, work):
    tag = "<router-outlet></router-outlet>"
    cases = [
        ("main.nx", "root: Shell, ", "", "main.nx", "routes", "routes require explicit root"),
        ("shell.html", tag, "", "main.nx", "routes", "missing router-outlet"),
        ("shell.html", tag, tag + "𠮷" + tag, "shell.html", "router-outlet", "duplicate router-outlet"),
        ("settings.html", tag, "", "app-routes.nx", "children", "missing router-outlet"),
        ("settings.html", tag, tag + "𠮷" + tag, "settings.html", "router-outlet", "duplicate router-outlet"),
        ("settings.html", tag, "@if (true) {" + tag + "}", "settings.html", "router-outlet", "expected fixed"),
        ("settings.html", tag, tag.replace(">", ' name="side">', 1), "settings.html", "name", "expected empty"),
        ("security.html", "<h1>", tag + "<h1>", "security.html", "router-outlet", "router-outlet requires"),
        ("settings-routes.nx", '"security"', '"/security"', "settings-routes.nx", '"/security"', "relative child"),
        ("settings-routes.nx", ', component: Profile', '', "settings-routes.nx", '""', "component or children"),
        ("settings-routes.nx", 'path: "copy"', 'path: "copy", outlet: "side"', "settings-routes.nx", "outlet", "unsupported"),
        ("app-routes.nx", "children: SettingsRoutes", "children: []", "app-routes.nx", "[", "empty route list"),
        ("app-routes.nx", "children: SettingsRoutes", "children: Home", "app-routes.nx", "Home", "imported @Routes"),
        ("menu.html", '="/api/settings/copy"', '="/copy"', "menu.html", "/copy", "route is not registered"),
        ("app-routes.nx", "import { Home }", "import { Profile } from './profile.nx';\nimport { Home }",
         "search.nx", "responses", "missing DI scope BoardScope"),
    ]
    check_cases(sdk, app, work, cases)


def check_cases(sdk, app, work, cases):
    invoke, position = UI["invoke"], UI["position"]
    builds = []
    for profile, flags in PROFILES:
        invoke(sdk, app, "build", *flags)
        path = app / "out" / profile / "main.mjs"
        builds.append((flags, path, path.read_bytes()))
    for file, old, change, at, token, reason in cases:
        page, origin = app / file, app / at
        good = page.read_text()
        assert old in good
        bad = good.replace(old, change, 1)
        if reason == "routes require explicit root":
            # Leaving the unregistered Shell import would fail target
            # selection before reaching the route table.
            bad = bad.replace("import { Shell } from './shell.nx';", "")
        if at == "search.nx":
            # The first route under the layout supplies the scope. A second
            # path to the same component without that layout must still fail.
            bad = bad.replace('component: Home', 'component: Profile')
        page.write_text(bad)
        text = origin.read_text()
        start = text.rindex(token)
        if token == "router-outlet":
            start = text.rindex("<router-outlet") + 1
        if token == "responses":
            start = text.index("responses:")
        prefix = text[:start]
        lines = invoke(sdk, app, "check", bad=True)
        assert lines[:3] == [str(origin), str(1 + prefix.count("\n")), str(1 + len(prefix.split("\n")[-1]))], (file, lines, prefix)
        assert reason in lines[3], lines
        for flags, output, saved in builds:
            assert invoke(sdk, app, "build", *flags, bad=True) == lines
            assert output.read_bytes() == saved
        assert invoke(sdk, app, "editor", page, "diagnostics", 0, editor=True, bad=True) == lines
        page.write_text(good)
        overlay = work / "overlay"
        overlay.write_text(bad)
        assert invoke(sdk, app, "editor", page, "diagnostics", 0, page, overlay, editor=True, bad=True) == lines
        with UI["session"](sdk / "bin/naxus-lsp", app) as client:
            assert not client.update(page, 1, opening=True)
            for version in (2, 3):
                if version == 3:
                    page.write_text(bad)
                errors = client.update(page, version, bad)
                if origin != page:
                    assert not errors
                    while not client.diagnostics.get(origin.as_uri()):
                        client.read()
                    errors = client.diagnostics[origin.as_uri()]
                issue, = errors
                assert issue["message"] == lines[3] and issue["range"]["start"] == position(prefix), issue
                if len(lines) > 4:
                    assert lines[4:] == ["span", str(len(token))], lines
                    assert issue["range"]["end"] == position(prefix + token)
            page.write_text(good)
            assert not client.update(page, 4, good)
            while client.diagnostics.get(origin.as_uri()):
                client.read()
        print(file, "->", at, *lines[1:], flush=True)


def browser(work, url, module, unmount):
    check_responses(work, url)
    prior = reads(work)
    events, errors, held, frames, scripts, requests = [], [], [], [], [], []

    def observe(msg):
        kind, data = msg["method"], msg.get("params", {})
        if kind == "Runtime.consoleAPICalled":
            events.extend(a.get("value") for a in data["args"])
        elif kind == "Runtime.exceptionThrown":
            errors.append(data["exceptionDetails"])
        elif kind == "Network.requestWillBeSent":
            if data["request"]["url"].endswith("/api/settings/data"):
                requests.append(data["requestId"])
        elif kind == "Fetch.requestPaused":
            held.append(data)
        elif kind == "Debugger.paused":
            frames.append(data["callFrames"][0])
        elif kind == "Debugger.scriptParsed" and data.get("isModule") and data["url"].endswith("/main.mjs"):
            scripts.append(data["scriptId"])

    with INSTANCES["DEV"]["tab"](INSTANCES["CHROME"], work / "chrome", url,
                                  commands=True, on_event=observe) as (ev, send):
        def command(method, **params):
            reply = send(method, **params)
            assert "result" in reply, (method, reply)
            return reply["result"]

        def wait(test):
            until(lambda: command("Runtime.getIsolateId") and test())

        command("Runtime.enable")
        command("Network.enable")
        command("Debugger.enable")
        command("Fetch.enable", patterns=[{"urlPattern": "*/test/search", "requestStage": "Response"}])
        until(lambda: ev("document.readyState === 'complete' && !!document.querySelector('#other h1')"))
        assert reads(work) == prior + 1
        seeds = ev("[...document.querySelectorAll('template[data-nx-route]')].map(t=>[t.dataset.nxRoute,t.dataset.nxVersion])")
        assert len(seeds) == 2 and seeds[0] == seeds[1] and seeds[0][0] == "2" and seeds[0][1], seeds
        assert ev("[...document.querySelectorAll('h1')].map(n=>n.textContent)") == ["公開情報"] * 2
        ev("""window.parents = [...document.querySelectorAll('section')];
              window.menus = [...document.querySelectorAll('app-menu')];
              window.fields = [...document.querySelectorAll('input')];
              window.headings = [...document.querySelectorAll('h1')];
              window.tree = () => ['app','other'].map(id => {
                const owner = document.getElementById(id);
                return [...owner.querySelectorAll('section,app-menu,router-outlet,h1,input,p')].map(
                  n => [n.localName, n.parentElement.localName]);
              });
              window.direct = tree();
              fields[0].value = '親編集'; fields[3].value = '子編集';
              fields[3].focus(); fields[3].setSelectionRange(1,2);
              window.before = history.length;
              window.tokens = new Set(); window.made = 0; window.lost = 0;
              window[Symbol.for('naxus.components')] = (phase, token) => {
                if (phase === 0) { tokens.add(token); made++; }
                if (phase === 3) { if (!tokens.delete(token)) throw Error('duplicate destroy'); lost++; }
              };0""")
        reply = command("Runtime.evaluate", expression='import("/main.mjs")', awaitPromise=True)
        assert "exceptionDetails" not in reply, str(reply)[:1000]
        until(lambda: ev("document.querySelectorAll('nav a').length >= 8"))
        # Offscreen menu slots are lazy. The first user event attaches them.
        ev("menus.forEach(m=>m.dispatchEvent(new Event('focusin')))")
        wait(lambda: events.count("+menu") == 2)
        assert ev("[...parents,...menus,...headings,...fields].every(n => n.isConnected)")
        assert ev("fields.map(n=>n.value)") == ["親編集", "左", "親右", "子編集"]
        assert ev("fields[3]===document.activeElement && fields[3].selectionStart===1 && fields[3].selectionEnd===2")
        assert ev("[...document.querySelectorAll('p')].map(p=>p.textContent)") == ["親編集", "左", "親右", "子編集"]
        assert ev("headings.every(n => n.textContent==='公開情報') && before===history.length")
        assert not requests and ev("made===8 && !lost && tokens.size===8"), (requests, events)
        assert reads(work) == prior + 1
        assert ev("tree()") == ev("direct")
        print("direct URL, two Native layouts, DOM, edits, selection, Native GET 1, resume GET 0", flush=True)

        def go(index):
            ev(f"menus[0].querySelectorAll('a')[{index}].click()")

        def screen(path):
            until(lambda: ev("location.pathname") == path)
            assert ev("parents.every(n=>n.isConnected) && menus.every(n=>n.isConnected)")
            assert ev("fields[0].value==='親編集' && fields[2].value==='親右'")

        go(2)
        screen("/api/settings/copy")
        assert ev("made===10 && lost===2 && headings.every(h=>!h.isConnected)")
        until(lambda: ev("[...document.querySelectorAll('h1')].map(n=>n.textContent)") == ["公開情報"] * 2)
        assert len(requests) == 2
        assert reads(work) == prior + 3
        payload(work, '{"title":"更新後"}')
        ev("history.back()")
        screen("/api/settings/security")
        until(lambda: ev("[...document.querySelectorAll('h1')].map(n=>n.textContent)") == ["更新後"] * 2)
        assert ev("tree()") == ev("direct")
        assert len(requests) == 4 and reads(work) == prior + 5
        ev("""window.current = parents.map(p=>p.querySelector(':scope > router-outlet > input'));
              current[1].value='戻った後'; current[1].dispatchEvent(new Event('input'));0""")
        assert ev("[...document.querySelectorAll('p')].map(p=>p.textContent)") == ["親編集", "", "親右", "戻った後"]
        print("same parent and leaf after CSR, fresh data once per new host, edits isolated", flush=True)
        ev("history.forward()")
        screen("/api/settings/copy")
        assert ev("history.length===before+1")
        ev("parents[0].querySelectorAll('button')[3].click()")
        screen("/api/settings/security")
        ev("parents[0].querySelectorAll('button')[4].click()")
        screen("/api/settings")
        assert ev("history.length===before+2")
        assert ev("document.querySelectorAll('app-search').length===4")
        assert events.count("+profile") == 2 and events.count("-security") == 10, events
        print("sibling identity, history back/forward, navigate/replace passed", flush=True)

        def search(text, button):
            ev(f"""window.panel = document.querySelector('app-search');
                   window.field = panel.querySelector('input');
                   field.value='{text}'; field.dispatchEvent(new Event('input'));
                   panel.querySelectorAll('button')[{button}].click()""")

        search("東", 0)
        search("東", 1)
        wait(lambda: held)
        go(1)
        go(0)
        search("京", 0)
        ev("parents[0].querySelectorAll('button')[1].click()")
        assert ev("[...document.querySelectorAll('app-search')].map(p=>p.querySelector('p').textContent)") == ["0"] * 4
        ev("parents[0].querySelectorAll('button')[2].click()")
        assert ev("[...document.querySelectorAll('app-search')].map(p=>p.querySelector('p').textContent)") == ["2", "0", "0", "0"]
        send("Fetch.continueResponse", requestId=held.pop()["requestId"])
        search("京", 1)
        wait(lambda: held)
        script_id, = scripts
        line = module.splitlines().index(b"    if (!live() || delivering) return;")
        bp = command("Debugger.setBreakpoint", location={"scriptId": script_id, "lineNumber": line})
        command("Fetch.continueResponse", requestId=held.pop()["requestId"])
        wait(lambda: frames)
        frame, = frames

        def inspect(expression):
            result = command("Debugger.evaluateOnCallFrame", callFrameId=frame["callFrameId"],
                             expression=expression, includeCommandLineAPI=True, returnByValue=True)
            assert "exceptionDetails" not in result, result
            return result["result"]["value"]

        assert inspect("[raw,owner.live,jobs.get(id)===job]") == ["2", True, True]
        # Registered screens use the host element as the key. The linker
        # omits unmount for automatic startup. Use the exact SDK function
        # in the paused module scope, without changing the generated files.
        assert inspect("window.stopHost = (" + unmount + "); true")
        assert inspect("""window.hosts = [...document.querySelectorAll('app-root')];
                          window.roots = hosts.map(n=>nxRoots.get(n));
                          window.counts = () => [nxOutlets.size,nxPending.size,jobs.size,nxRoots.size];
                          roots.length===2 && roots.every(c=>c.live)""")
        assert inspect("getEventListeners(menus[0].querySelectorAll('a')[1]).click[0].listener("
                       "new MouseEvent('click', {cancelable:true})); true")
        assert inspect("[owner.live,owner.off.length,jobs.get(id)===job]") == [False, 0, False]
        command("Debugger.removeBreakpoint", breakpointId=bp["breakpointId"])
        command("Debugger.resume")
        go(0)
        assert not any(e in ("doneL", "doneR") for e in events)
        assert ev("[...document.querySelectorAll('app-search')].map(p=>p.querySelector('p').textContent)") == ["0"] * 4
        print("old subscription, late response, queued completion and second host isolation passed", flush=True)

        baseline = ev("[tokens.size,made,lost]")
        initial = {e: events.count(e) for e in ("+layout", "-layout", "+menu", "-menu", "layout tick", "menu tick",
                                                "+profile", "-profile", "+security", "-security")}
        for batch in range(2):
            if batch:
                time.sleep(10.2)
            ev("""for(let i=0;i<50;i++) {
                menus[0].querySelectorAll('a')[1].click();
                menus[0].querySelectorAll('a')[0].click();
            }""")
        screen("/api/settings")
        for e, n in initial.items():
            assert events.count(e) - n == (200 if e[1:] in ("profile", "security") else 0), (e, n, events.count(e))
        assert ev("tokens.size") == baseline[0]
        assert ev("made-lost") == baseline[1] - baseline[2]
        assert ev("counts()") == [2, 0, 0, 2]
        ev("parents[0].querySelector('button').click()")
        for e in ("layout tick", "menu tick"):
            assert events.count(e) == initial[e] + 1
        ev("stopHost(hosts[0])")
        assert ev("!roots[0].live && roots[1].live")
        assert ev("!parents[0].isConnected && parents[1].isConnected && counts()[0]===1 && counts()[3]===1")
        ev("stopHost(hosts[1])")
        assert ev("roots.every(c=>!c.live && !c.host && !c.off.length && !c.children.length)")
        assert ev("counts()") == [0, 0, 0, 0]
        assert ev("tokens.size===0 && made===lost")
        assert events.count("-layout") == events.count("-menu") == 2
        assert not errors, errors[:1]
        print("100 round trips per host, no parent/menu recreation or resubscription, released", ev("lost"), flush=True)


def mismatched_host(work, url):
    # Only the second host has an old server build. The first one must keep
    # its actual DOM and user edits even while the other one starts afresh.
    assert reads(work) == 0
    payload(work, '{"title":"先行表示"}')
    with INSTANCES["DEV"]["tab"](INSTANCES["CHROME"], work / "mismatch", url,
                                  commands=True) as (ev, send):
        until(lambda: ev("document.readyState === 'complete' && !!document.querySelector('#other h1')"))
        assert reads(work) == 1
        ev("""window.old = [...document.querySelectorAll('section,h1,input')];
              window.left = document.querySelector('#app section router-outlet input');
              left.value = '維持';
              document.querySelector('#other template').setAttribute('data-nx-version', 'old');0""")
        payload(work, '{"title":"再取得"}')
        reply = send("Runtime.evaluate", expression='import("/main.mjs")', awaitPromise=True)
        assert "exceptionDetails" not in reply["result"], str(reply)[:500]
        until(lambda: ev("[...document.querySelectorAll('h1')].map(n=>n.textContent)") == ["先行表示", "再取得"])
        assert ev("old.map(n=>n.isConnected)") == [True] * 4 + [False] * 4
        assert ev("[...document.querySelectorAll('p')].map(p=>p.textContent)") == ["親左", "維持", "", ""]
        assert reads(work) == 2
    print("old version on one host, only that host remounted and fetched once", flush=True)


def parameters(sdk, work):
    # Reuse SettingsRoutes under a second prefix, including a typed path
    # parameter. A change of parent key must also replace an identical leaf.
    app = work / "teams"
    prepare(app)
    (app / "team.nx").write_text("struct Team { id: int; }\n")
    for name in ("app-routes.nx", "settings-layout.nx"):
        target = app / name
        target.write_text("import { Team } from './team.nx';\n" + target.read_text())
    routes = app / "app-routes.nx"
    routes.write_text(routes.read_text().replace(
        "children: SettingsRoutes }", "children: SettingsRoutes },\n"
        '      { path: "teams/:id", params: Team, component: SettingsLayout, children: SettingsRoutes }'))
    layout = app / "settings-layout.nx"
    layout.write_text(layout.read_text().replace(
        'navigate("/api/settings/security")', 'navigate("/teams/:id/security", new Team { id: 5 })').replace(
        'replace("/api/settings")', 'replace("/teams/:id/copy", new Team { id: 5 })').replace(
        'this.responses.finishFirst()', 'this.router.navigate("/teams/:id/copy", new Team { id: 6 })'))
    source = cli(sdk, app, "check", "--ssr-source")
    for profile, flags in PROFILES:
        root = work / ("teams-" + profile)
        root.mkdir()
        cli(sdk, app, "build", *flags)
        with server(sdk, root, profile, flags, source, app / "out" / profile) as url, INSTANCES["DEV"]["tab"](
                INSTANCES["CHROME"], root / "chrome", url, commands=True) as (ev, send):
            until(lambda: ev("!!document.querySelector('#other h1')"))
            reply = send("Runtime.evaluate", expression='import("/main.mjs")', awaitPromise=True)
            assert "exceptionDetails" not in reply["result"], str(reply)[:500]
            for button, path, keep in [(3, "/teams/5/security", False), (4, "/teams/5/copy", True),
                                       (1, "/teams/6/copy", False)]:
                ev("""window.parents = [...document.querySelectorAll('section')];
                      window.headings = [...document.querySelectorAll('h1')];0""")
                ev(f"parents[0].querySelectorAll('button')[{button}].click()")
                until(lambda: ev("location.pathname") == path)
                assert ev("parents.map(n=>n.isConnected)") == [keep, keep]
                assert ev("headings.map(n=>n.isConnected)") == [False, False]
                assert ev("document.querySelectorAll('h1').length") == 2
        print(profile, "shared table, typed parent parameter retained then replaced on both hosts", flush=True)


def main(sdk, work):
    app = work / "app"
    prepare(app)
    diagnostics(sdk, app, work)
    source = cli(sdk, app, "check", "--ssr-source")
    assert "renderPage2(" in source and "renderPage1(" not in source
    for profile, flags in PROFILES:
        print(profile, flush=True)
        cli(sdk, app, "build", *flags)
        module = (app / "out" / profile / "main.mjs").read_bytes()
        assert b"nxPermitted" not in module and b"canActivate" not in module
        root = work / profile
        root.mkdir()
        with server(sdk, root, profile, flags, source, app / "out" / profile) as url:
            # Verify the exact request counts before the rapid navigation
            # scenario, which deliberately leaves responses in flight.
            mismatched_host(root, url)
            browser(root, url, module, (sdk / "runtime/js/nxUnmount.mjs").read_text())
    dynamic_parent_child(sdk, work)
    parameters(sdk, work)
    route_guards.run(sdk, work, server, INSTANCES, check_cases, UI)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    signal.alarm(240)
    with TemporaryDirectory() as tmp:
        main(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
