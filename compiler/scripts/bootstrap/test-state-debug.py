"""Exercise the product debugger. Only disposable HTML/SDK fixtures drive or fault the app."""
from collections import Counter
import json
from pathlib import Path
import runpy
import shutil
import sys
from tempfile import TemporaryDirectory

COMP = runpy.run_path(str(Path(__file__).with_name('test-component-debug.py')))
session, dom, HMR = (COMP[k] for k in ('session', 'dom', 'HMR'))
until = HMR['until']
# Count actual setters independently, excluding the test's native input write.
DRIVER = """
<script>
const writes = new WeakMap(), hit = node => writes.set(node, (writes.get(node) || 0) + 1);
function capture(proto, key) {
  const d = Object.getOwnPropertyDescriptor(proto, key);
  Object.defineProperty(proto, key, {...d, set(v) { d.set.call(this,v); hit(this); }});
  return d.set;
}
const type = capture(HTMLInputElement.prototype, "value");
capture(CharacterData.prototype, "data");
const attr = Element.prototype.setAttribute;
Element.prototype.setAttribute = function(k,v) {
  attr.call(this,k,v);
  if (k === "data-query") hit(this);
};
addEventListener("load", async () => {
  const one = q => document.querySelector(q);
  const send = path => fetch("http://127.0.0.1:PORT/" + path);
  function edit(v) {
    type.call(one("input"),v);
    one("input").dispatchEvent(new Event("input"));
  }
  async function report() {
    await new Promise(requestAnimationFrame);
    const p = document.querySelectorAll("#search p");
    const nodes = p.length ? [one("input"), p[0].childNodes[1], p[1].childNodes[1], p[0]] : [];
    const counts = nodes.map(n => { const value = writes.get(n)||0; writes.delete(n); return value; });
    await send("dom/" + document.querySelectorAll("li").length + "/" + counts.join(""));
  }
  await report();
  let items;
  for (;;) {
    const cmd = await (await send("next")).text();
    if (!cmd) { await new Promise(r => setTimeout(r, 12)); continue; }
    if (cmd.startsWith("q:")) edit(cmd.slice(2));
    if (cmd === "clear") one("#search").lastElementChild.click();
    if (cmd === "burst") for (const q of ["東京","京","大阪"]) edit(q);
    if (cmd === "back") { edit("京"); edit("大阪"); }
    if (cmd === "theme") one("app-appearance button").click();
    if (cmd === "example") one(".choices").children[2].click();
    if (cmd === "first") { edit("Store 一覧"); await 0; items = [...document.querySelectorAll("#app li")]; }
    if (cmd === "move") {
      edit("一覧 Store"); await 0;
      if (![...document.querySelectorAll("#app li")].every((li,i)=>li===items[1-i])) throw Error("lost row");
    }
    if (cmd === "about") document.links[1].click();
    if (cmd === "home") document.links[0].click();
    if (cmd === "city") { one("select").value="27"; one("select").dispatchEvent(new Event("change")); }
    if (cmd === "active") one("input[type=checkbox]").click();
    if (cmd === "load") one("form").lastElementChild.click();
    if (cmd === "compose") {
      one("input").dispatchEvent(new CompositionEvent("compositionstart"));
      edit("private-ime");
      one("input").dispatchEvent(new CompositionEvent("compositionend"));
    }
    if (cmd === "init") recover();
    if (cmd === "reload") return location.reload();
    if (cmd === "gap") __naxusComponent("!event 999999 0 0 0 0 0 0 0 0 0 0;");
    if (cmd === "many") for (let i=0;i<110;++i) edit("大阪");
    if (cmd === "stop") { edit("private-test"); stopBoth(); }
    if (cmd.startsWith("fault")) { window.fault=cmd;edit(cmd);await 0;window.fault=""; }
    await 0;
    await report();
  }
});
</script>
"""


def fixture(root, name):
    return shutil.copytree(COMP['ROUTING']['EXAMPLES'] / name, root / name, ignore=COMP['ROUTING']['IGNORE'])


def read(c, cmd='traceHistory', **params):
    r = c.call(cmd, **params)
    assert r['complete'], (cmd, r.get('latest'), r.get('events', [])[-3:])
    text = json.dumps(r, ensure_ascii=False)
    for secret in ('東京', '大阪', '名古屋', 'private-', '/Users/', '/private/', '一覧 Store', 'Reentrant Store'):
        assert secret not in text, secret
    return r


def wait_actions(c, count):
    # The independent DOM report may beat the debugger pipe.
    def done():
        a = history(c)
        if len(a) == count and a[-1]['renderStatus'] == 'finished':
            return a
    return until(done)


def history(c):
    return read(c, 'actionHistory')['actions']


def events(c, **params):
    return read(c, limit=1000, **params)['events']


def stores(c):
    return read(c, 'stores')['stores']


def city(sdk, root):
    app = fixture(root, 'store')
    with session(sdk, app, trace=True, driver=DRIVER) as (c, page, port):
        dom(page, '3/0111')
        COMP['DEBUG']['parity'](sdk / 'bin/naxus', app, COMP['ENV'], port)
        assert stores(c)[0]['subscriptions'] == 4
        initial = events(c)
        assert not history(c)
        fixed = [(2, 4), (1, 10), (1, 15), (1, 8)]
        def writes(rows):
            return ''.join(str(sum(r['event'] == 'domWrite' and r['instance'] == owner and r['binding'] == key
                                   for r in rows)) for owner, key in fixed)
        assert writes(initial) == '0111'
        checks = [('q:京', '2/0111'), ('q:京', '2/0000'), ('q:東京', '1/0111'), ('q:大阪', '1/0101'),
                  ('q:札幌', '0/0111'), ('q:名古屋', '0/0101'), ('clear', '3/1111')]
        mark = initial[-1]['seq']
        for i, (cmd, expected) in enumerate(checks, 1):
            dom(page, expected, cmd)
            until(lambda: any(e['event'] == 'flushed' for e in events(c, after=mark)))
            rows = events(c, after=mark)
            assert writes(rows) == expected[2:], rows
            assert writes(events(c, actionId=i)) == expected[2:]
            flush, = [r for r in rows if r['event'] == 'flushed']
            assert flush['writes'] == sum(r['event'] == 'domWrite' for r in rows)
            if i == 2:
                assert flush['writes'] == flush['structures'] == 0
            else:
                assert any(e['event'] == 'input' and e['fromInstance'] == 1 and e['instance'] == 2 for e in rows)
            mark = rows[-1]['seq']
        a = history(c)
        assert [v['revision'] for v in a] == [1, 1, 2, 3, 4, 5, 6]
        assert a[1]['result'] == 'unchanged' and not a[1]['selectors'] and not a[1]['deliveries']
        assert [s['result'] for s in a[3]['selectors']] == ['changed', 'changed', 'equal']
        assert [s['result'] for s in a[5]['selectors']] == ['changed', 'equal', 'skipped']
        assert a[3]['changedFields'] == ['query'] and a[3]['type'] == 'SetQuery'
        rows = events(c)
        assert Counter(r['name'] for r in rows if r['event'] == 'evaluate') == dict(keyword=7, results=7, count=6)
        assert Counter(r['selector'] for r in rows if r['event'] in ['notify', 'initialNotify']) == dict(keyword=7, results=6, count=10)
        assert all(r['source']['path'].endswith('.html') for r in rows if r['event'] == 'domWrite')
        assert c.call('componentHistory')['latest'] == 4
        dom(page, '1/0111', 'burst')
        a = wait_actions(c, 10)
        assert a[7]['flushes'] == a[8]['flushes'] == a[9]['flushes'] == [8], [(x['actionId'], x['flushes']) for x in a]
        dom(page, '1/0000', 'back')
        wait_actions(c, 12)
        assert not any(r['event'] == 'domWrite' for r in events(c, actionId=12))
        source = 'features/search/search-state.nx'
        update, = [n for n, line in enumerate((app / source).read_text().splitlines(), 1)
                   if 'ctx.setState(' in line]
        c.call('break', file=source, line=update)
        page.commands.put('q:京'.encode())
        stop = c.event('paused')['pauseId']
        assert read(c, 'actionHistory', pauseId=stop)['actions'][-1]['result'] == 'running'
        assert stores(c)[0]['revision'] == 11
        c.call('continue', pauseId=stop)
        dom(page, '2/0111')
        c.call('clear', breakpoint=1)
        c.call('stores', pauseId=stop, error='stale-pause')
        c.call('traceHistory', limit=0, error='invalid-limit')
        c.call('actionHistory', after=100, error='invalid-cursor')
        c.call('traceHistory', actionId=100, error='unknown-action')
        page.commands.put(b'reload')
        assert c.event('ready')['generation'] == 1
        dom(page, '3/0111')
        c.call('stores', epoch=1, error='stale-epoch')
        assert not read(c, 'actionHistory', epoch=2)['actions']
        dom(page, '1/0111', 'q:大阪')
        file = app / 'features/search/search.html'
        original = file.read_text()
        file.write_text(original.replace('都市名検索', '{{missing}}'))
        c.event('buildFailed')
        assert read(c, 'stores', generation=1, epoch=2)['stores'][0]['revision'] == 1
        file.write_text(original.replace('都市名検索', '検索画面'))
        assert c.event('ready')['generation'] == 2
        dom(page, '3/0111')
        c.call('stores', generation=1, error='stale-generation')
        assert read(c, 'stores', epoch=3)['stores'][0]['revision'] == 0
        dom(page, '3/0000', 'gap')
        until(lambda: not c.call('traceHistory')['complete'])
        assert c.call('components')['complete']
    print('City setters, 7/6/7-7-6/7-6-10, coalescing, pause, epochs and gaps passed', flush=True)


def site(sdk, root):
    app = HMR['fixture'](root, 'site')
    entry = app / 'main.nx'
    entry.write_text(entry.read_text().replace('return 0.0;', 'this.ui.unmount("unused");this.ui.mount<AppComponent>("other");return 0.0;'))
    local = HMR['instrument'](sdk, root, 'window.stopBoth=()=>{nxUnmount("app");nxUnmount("other")};')
    with session(local, app, trace=True, driver=DRIVER) as (c, page, _):
        dom(page, '12/')
        start = stores(c)
        assert len(start) == 4 and sum(x['scope'] == 'app' for x in start) == 2
        assert sum(x['subscriptions'] for x in start) == 8
        dom(page, '8/', 'first')
        dom(page, '8/', 'move')
        wait_actions(c, 2)
        r = events(c, actionId=2)
        assert sum(x['event'] == 'reuse' for x in r) == 2 and sum(x['event'] == 'move' for x in r) == 1, r
        assert len({x['regionId'] for x in r if x['event'] in ('reuse', 'move')}) == 2
        dom(page, '8/', 'theme')
        dom(page, '8/', 'example')
        actions = wait_actions(c, 4)
        assert [x['type'] for x in actions] == ['FilterDocs', 'FilterDocs', 'SetLight', 'SelectExample']
        assert [len(x['deliveries']) for x in actions] == [1, 1, 4, 2]
        assert [x['name'] for x in actions[0]['selectors']] == ['keyword']
        assert not any(e.get('selector') == 'keyword' for e in events(c, actionId=3))
        dom(page, '0/', 'about')
        until(lambda: len(stores(c)) == 2)
        assert len(stores(c)) == 2 and sum(x['subscriptions'] for x in stores(c)) == 4
        dom(page, '12/', 'home')
        until(lambda: len(stores(c)) == 4)
        assert {x['id'] for x in start} & {x['id'] for x in stores(c)} == {1, 2}
        dom(page, '0/', 'stop')
        wait_actions(c, 5)
        assert sum(x['subscriptions'] for x in stores(c)) == 0 and not c.call('components')['components']
        assert any(r['event'] == 'cancelled' for r in events(c, actionId=5))
    print('Two hosts, shared and scoped stores, keyed moves, cancellation and disposal passed', flush=True)


def forms(sdk, root):
    app = fixture(root, 'forms')
    with session(sdk, app, trace=True, driver=DRIVER) as (c, page, port):
        dom(page, '0/')
        COMP['DEBUG']['parity'](sdk / 'bin/naxus', app, COMP['ENV'], port)
        assert stores(c)[0]['implementation'] == 'product'
        for cmd in ['q:private-test', 'city', 'active', 'load', 'compose']:
            dom(page, '0/', cmd)
        actions = wait_actions(c, 5)
        assert [a['changedFields'] for a in actions] == [['title'], ['city'], ['active'], ['title', 'city'], ['title']], actions
        assert [a['selectors'][0]['result'] for a in actions] == ['patch', 'patch', 'patch', 'direct', 'patch']
        assert sum(e['event'] == 'domWrite' and 'flushId' not in e for e in events(c, actionId=4)) == 2
    print('Product Store, partial slots, synchronous writes and composition passed', flush=True)


def failures(sdk, root):
    app = fixture(root, 'store')
    local = shutil.copytree(sdk, root / 'sdk')
    runtime = local / 'packages/@naxus/store/selection.mjs'
    mount = local / 'runtime/js/nxMount.mjs'
    mount.write_text(mount.read_text().replace('  node.data = value;', """
  if (window.fault==="faultRender") throw Error("private-render");
  node.data = value;""") + """
window.recover = () => {
  nxDestroy(nxRoots.get("search"));
  nxRoots.delete("search");
  window.fault = "initial";
  try { nxMount("search"); } catch {}
  window.fault = "";
  nxMount("search");
};
""")
    runtime.write_text(runtime.read_text().replace('          send(nxValueCopy', """
          if (window.fault==="initial") throw Error("private-initial");
          send(nxValueCopy""").replace('reduce(next, action);', '''
        if (window.fault==="faultAction") throw Error("private-action");
        if (window.fault==="faultNested") try { this.dispatch(reduce,action); } catch {}
        reduce(next, action);''').replace('const value = project(next);', '''
      if (window.fault==="faultSelector") throw Error("private-projection");
      const value = project(next);''').replace('entry.send(nxValueCopy', '''
        if (window.fault==="faultDelivery") throw Error("private-delivery");
        entry.send(nxValueCopy'''))
    with session(local, app, trace=True, driver=DRIVER) as (c, page, _):
        dom(page, '3/0111')
        for cmd in ['faultAction', 'faultSelector', 'faultDelivery']:
            dom(page, '3/1000', cmd)
        dom(page, '3/0101', 'faultNested')
        until(lambda: len(history(c)) == 5 and history(c)[3]['renderStatus'] == 'finished')
        a = history(c)
        assert [x['result'] for x in a] == ['actionFailed', 'selectorFailed', 'deliveryFailed', 'committed', 'reentrantRejected'], a
        assert not a[1]['changedFields'] and a[2]['changedFields'] == ['query']
        assert [x['revision'] for x in a] == [0, 0, 1, 2, 1] and a[-1]['parentActionId'] == 4
        dom(page, '3/0001', 'faultRender')
        wait_actions(c, 6)
        assert any(r['event'] == 'renderFailed' for r in events(c, actionId=6))
        dom(page, '3/0111', 'init')
        until(lambda: any(x['id'] == 3 and x['subscriptions'] == 4 for x in stores(c)))
        assert len(stores(c)) == 1
        assert sum(r['event'] == 'initialFailed' for r in events(c)) == 1
    print('Rollback, delivery failure, reentry, render failure and initial subscription cleanup passed', flush=True)


def nested(sdk, root):
    # Identical Action types go to different receivers. Dispatch the second
    # synchronously during delivery, with a snapshot read inside that callback.
    app = fixture(root, 'store')
    folder = app / 'features/search'
    (folder / 'audit-model.nx').write_text('struct AuditModel { recent: string = ""; }\n')
    (folder / 'audit-state.nx').write_text("""import { State } from '@naxus/store/state';
import { Action } from '@naxus/store/action';
import { Selector } from '@naxus/store/selector';
import { SetQuery } from './set-query.nx';
import { AuditModel } from './audit-model.nx';
@State(AuditModel)
class AuditState {
  @Action(SetQuery)
  save(ctx: StateContext<AuditModel>, action: SetQuery): void { ctx.setState(patch({ recent: action.value })); }
  @Selector()
  last(model: AuditModel): string { return model.recent; }
}
""")
    entry = folder / 'search-component.nx'
    entry.write_text("import { AuditState } from './audit-state.nx';\n" + entry.read_text()
                     .replace('constructor(', 'constructor(private audit: Store<AuditState>, ')
                     .replace('this.query = value;', '''this.query = value;
    if (value != "") {
      this.audit.dispatch(new SetQuery { value: this.store.snapshot(SearchState.keyword) });
    }'''))
    with session(sdk, app, trace=True, driver=DRIVER) as (c, page, _):
        dom(page, '3/0111')
        dom(page, '1/0111', 'q:大阪')
        until(lambda: len(history(c)) == 2 and history(c)[0]['renderStatus'] == 'finished')
        a, b = history(c)
        assert a['type'] == b['type'] == 'SetQuery' and a['store'] != b['store']
        assert (a['state'], b['state']) == ('SearchState', 'AuditState')
        assert b['parentActionId'] == a['actionId'] and b['renderStatus'] == 'none'
        assert b['changedFields'] == ['recent'] and b['deliveries'] == []
        assert any(e['event'] == 'snapshot' and e['actionId'] == 1 for e in events(c))
    print('Same Action, distinct Stores, nested dispatch and snapshot passed', flush=True)


def rings(sdk, root):
    app = fixture(root, 'store')
    with session(sdk, app, trace=True, driver=DRIVER) as (c, page, _):
        dom(page, '3/0111')
        for i in range(40):
            dom(page, '1/0000' if i else '1/0111', 'many')
            until(lambda: read(c, 'actionHistory', limit=1)['latest'] == (i + 1) * 110)
        a = read(c, 'actionHistory', limit=1)
        assert a['lost'] == 304 and a['oldest'] == 305 and a['actions'][0]['detailsExpired']
        e = read(c, limit=1)
        assert e['lost'] == e['latest'] - 16384 and e['lost'] > 0
        c.call('traceHistory', actionId=1, error='expired-action')
        assert stores(c)[0]['subscriptions'] == 4 and c.call('componentHistory')['latest'] == 4
    with session(sdk, fixture(root / 'off', 'store'), driver=DRIVER) as (c, page, _):
        dom(page, '3/0111')
        for cmd in ['stores', 'actionHistory', 'traceHistory']:
            c.call(cmd, error='trace-disabled')
    print('4400 actions, independent bounded rings, pagination and opt-in passed', flush=True)


if __name__ == '__main__':
    with TemporaryDirectory() as tmp:
        cases = {fn.__name__: fn for fn in (city, site, forms, failures, nested, rings)}
        for case in sys.argv[2:] or cases:
            cases[case](Path(sys.argv[1]).resolve(), Path(tmp) / case)
