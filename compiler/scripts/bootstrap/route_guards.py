"""Guard integration tests using the compiled Naxus app and browser history."""
from pathlib import Path
import shutil

from fixtures_support import prepare_nested_routing
from nested_server import register_loopback_hosts
from js_browser import cli, PROFILES


def prepare(app):
    # The production assembly also uses these guards at their original paths.
    prepare_nested_routing(app)
    fixtures = Path(__file__).resolve().parent / "fixtures/route-guards"
    shutil.copytree(fixtures, app, dirs_exist_ok=True)
    (app / "team.nx").write_text("struct Team { id: int; }\n")
    layout = app / "settings-layout.nx"
    layout.write_text("import { Team } from './team.nx';\n" + layout.read_text().replace(
        "this.responses.finishSecond()", 'this.router.navigate("/teams/:id", new Team { id: 5 })'))
    root = app / "app-routes.nx"
    root.write_text("import { Team } from './team.nx';\n"
                    "import { DraftGuard } from './draft-guard.nx';\n"
                    "import { SettingsGuard } from './settings-guard.nx';\n" +
                    root.read_text().replace("children: SettingsRoutes",
                                             "canActivateChild: [SettingsGuard], children: SettingsRoutes").replace(
                        "    ] }", '    ] },\n    { path: "/teams/:id", params: Team, component: Home, '
                        'canMatch: [SettingsGuard] },\n    { path: "/teams/:id", params: Team, component: Home, '
                        'canActivate: [SettingsGuard] }'))


def browser(work, url, instances, denied=False, legacy=False):
    events, errors = [], []
    until = instances["until"]

    def observe(message):
        if message["method"] == "Runtime.consoleAPICalled":
            events.extend(a.get("value") for a in message["params"]["args"])
        if message["method"] == "Runtime.exceptionThrown":
            errors.append(message["params"]["exceptionDetails"])

    initial = "/api/settings/security"
    copy = "/api/settings/copy"
    suffix = "?tab=denied" if denied else "?tab=one#edit"
    relative = initial + suffix
    with instances["DEV"]["tab"](instances["CHROME"], work, url + suffix,
                                 commands=True, on_event=observe) as (ev, send):
        send("Runtime.enable")
        until(lambda: ev("document.readyState==='complete' && !!document.querySelector('#other h1')"))
        ev("""window.seed = [...document.querySelectorAll('h1')];
              window.created = 0; window.destroyed = 0; window.pops = 0;
              window.addEventListener('popstate', () => pops++);
              window[Symbol.for('naxus.components')] = (phase, token) => {
                if (phase === 0) created++;
                if (phase === 3) destroyed++;
              };0""")
        if legacy:
            # Exercise browsers without a Navigation API entry index.
            ev("Object.defineProperty(window,'navigation',{value:undefined});0")
            assert ev("typeof navigation === 'undefined'")
            ev("history.replaceState({screen:'dashboard'}, '', location.href)")
        reply = send("Runtime.evaluate", expression='import("/main.mjs")', awaitPromise=True)
        assert "exceptionDetails" not in reply["result"], str(reply)[:400]
        if denied:
            assert ev("seed.every(n=>!n.isConnected) && !document.querySelector('section,h1')")
            assert "+security" not in events and events.count("enter") == 1, events
            assert not errors, errors[:1]
            return

        if legacy:
            assert ev("history.state.nxPosition === 0 && history.state.screen === 'dashboard'")
        assert ev("seed.every(n=>n.isConnected)")
        ev("""window.sections=[...document.querySelectorAll('section')];
              window.menus=[...document.querySelectorAll('app-menu')];
              menus.forEach(n=>n.dispatchEvent(new Event('focusin')));0""")
        until(lambda: ev("document.querySelectorAll('nav a').length===8"))
        assert events[:5] == ["child", initial, "enter", initial, relative], events
        assert events.count("child") == events.count("enter") == 1
        assert "match" not in events, events  # generating href cannot run canMatch

        def right(button):
            ev(f"sections[1].querySelectorAll(':scope > router-outlet > button')[{button}].click()")

        def click(index):
            ev(f"menus[0].querySelectorAll('a')[{index}].click()")

        def before():
            ev("""window.oldViews = [...document.querySelectorAll('section,app-menu,h1,input')];
                  window.field = sections[1].querySelector(':scope > router-outlet > input');
                  field.value='未保存'; field.dispatchEvent(new Event('input')); field.focus();0""")
            return ev("[location.href,history.length,created,destroyed]")

        def unchanged(state):
            assert ev("[location.href,history.length,created,destroyed]") == state, events[-12:]
            assert ev("oldViews.every(n=>n.isConnected) && field.value==='未保存'")
            assert not errors, errors[:1]

        def rejected_pop(action):
            state = before()
            count = ev("pops")
            ev(f"history.{action}()")
            until(lambda: ev("pops") == count + 2)
            unchanged(state)

        right(0)
        state = before()
        click(2)
        unchanged(state)
        assert events[-8:] == ["match", copy, "leave", initial, relative, "leave", initial, relative], events
        ev("sections[0].querySelectorAll('button')[4].click()")  # replace
        unchanged(state)
        click(3)  # leave the parent as well
        unchanged(state)
        right(1)
        right(2)
        state = before()
        click(2)
        unchanged(state)
        assert events[-2:] == ["child", copy], events[-12:]
        right(3)
        ev("sections[0].querySelector(':scope > router-outlet > a').click()")
        unchanged(state)
        assert events[-3:] == ["enter", "/api/settings/closed", "/api/settings/closed"]
        click(2)
        until(lambda: ev("location.pathname") == copy)
        assert ev("seed.every(n=>!n.isConnected) && document.querySelectorAll('h1').length===2")
        assert ev("[history.length,created,destroyed]") == [state[1]+1, state[2]+2, state[3]+2]
        right(0)
        rejected_pop("back")
        assert events[-3:] == ["leave", copy, copy], events[-10:]
        right(1)
        ev("history.back()")
        until(lambda: ev("location.pathname+location.search+location.hash") == relative)
        if legacy:
            assert ev("history.state.screen === 'dashboard'")
        right(0)
        rejected_pop("forward")
        assert events[-3:] == ["leave", initial, relative], events[-10:]
        right(1)
        ev("history.forward()")
        until(lambda: ev("location.pathname") == copy)
        click(0)
        until(lambda: ev("document.querySelectorAll('app-search').length===4"))
        point = len(events)
        click(1)
        assert events[point:point+6] == ["leave", "/api/settings", "/api/settings"] * 2, events[point:]
        assert ev("sections.every(n=>n.isConnected) && menus.every(n=>n.isConnected)")
        assert events.count("+layout") == events.count("+menu") == 2
        point = len(events)
        ev("sections[0].querySelectorAll('button')[2].click()")
        until(lambda: ev("location.pathname") == "/teams/5")
        assert events[point:point+2] == ["match", "/teams/:id"], events[point:]
        assert events[point+8:point+11] == ["enter", "/teams/:id", "/teams/5"], events[point:]
        assert not errors, errors[:1]


def diagnostics(sdk, app, work, check_cases, ui):
    table = "settings-routes.nx"
    guard = "settings-guard.nx"
    root = "app-routes.nx"
    mode = "canActivate(route: RouteSnapshot)"
    leave = "canDeactivate(route: RouteSnapshot)"
    marker = "SettingsGuard], canDeactivate"
    (app / "route-snapshot.nx").write_text("struct RouteSnapshot { path: string; url: string; }")
    cases = [
        (table, "canMatch: [SettingsGuard]", "canMatch: SettingsGuard", table, "canMatch", "expected array"),
        (table, "canMatch: [SettingsGuard]", "canMatch: [Unknown]", table, "Unknown", "expected array"),
        (table, 'path: "closed"', 'path: "closed", canActivateChild: [SettingsGuard]',
         table, "SettingsGuard], component: Profile", "requires children"),
        (root, "component: Home", "component: Home, canDeactivate: [DraftGuard]",
         root, "DraftGuard]", "missing DI scope for DraftGuard"),
        ("draft-guard.nx", leave, "canDeactivate(route: RouteSnapshot, next: RouteSnapshot)",
         table, 'DraftGuard] },\n  { path: "security"', "expected canDeactivate"),
        ("draft-guard.nx", "this.draft.isSaved()", "unknown", "draft-guard.nx", "unknown", "undefined variable"),
        (guard, "class SettingsGuard {", "class SettingsGuard<T> {", root,
         "SettingsGuard], children", "expected canActivateChild"),
        (guard, "@naxus/router/route-snapshot", "./route-snapshot.nx", root,
         "SettingsGuard], children", "expected canActivateChild"),
        (guard, mode + ": boolean", mode + ": int", table, marker, "expected canActivate"),
    ]
    for replacement in ("canActivate()", "canActivate(route: string)", "canActivate<T>(route: T)",
                        "canActivate(route: RouteSnapshot<T>)"):
        cases.append((guard, mode, replacement, table, marker, "expected canActivate"))
    check_cases(sdk, app, work, cases)
    routes = app / table
    good = routes.read_text()
    bad = good.replace("canMatch: [SettingsGuard]", "canMatch: []")
    overlay = work / "overlay"
    overlay.write_text(bad)
    expected = [str(routes), "13", "11", "ambiguous route /api/settings/copy",
                str(routes), "12", "11", "previous route /api/settings/copy"]
    try:
        assert ui["invoke"](sdk, app, "editor", routes, "diagnostics", 0, routes, overlay,
                            editor=True, bad=True) == expected
        with ui["session"](sdk / "bin/naxus-lsp", app) as client:
            assert not client.update(routes, 1, opening=True)
            for version in (2, 3):
                if version == 3:
                    routes.write_text(bad)
                errors = client.update(routes, version, bad)
                assert [(e["message"], e["range"]["start"]) for e in errors] == [
                    (expected[3], {"line": 12, "character": 10}),
                    (expected[7], {"line": 11, "character": 10})], errors
            for args in [("check",), ("build",), ("build", "--release")]:
                assert cli(sdk, app, *args, fail=True).splitlines() == expected
            routes.write_text(good)
            assert not client.update(routes, 4, good)
    finally:
        routes.write_text(good)


def run(sdk, work, server, instances, check_cases, ui):
    app = work / "guards"
    prepare(app)
    register_loopback_hosts(app)
    diagnostics(sdk, app, work, check_cases, ui)
    source = cli(sdk, app, "check", "--ssr-source")
    for profile, flags in PROFILES:
        root = work / ("guards-" + profile)
        root.mkdir()
        cli(sdk, app, "build", *flags)
        with server(sdk, root, profile, flags, source, app / "out" / profile) as url:
            browser(root / "allowed", url, instances)
            browser(root / "legacy", url, instances, legacy=True)
            browser(root / "denied", url, instances, denied=True)
            print(profile, "guards: snapshot, fallback, two hosts, denied link, replace, back/forward with and without Navigation API passed", flush=True)
