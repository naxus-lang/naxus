"""Exercise Store<S> through emitted code, not a test-only application API."""
from pathlib import Path
import shutil
from component_browser import OBSERVE
from js_browser import PROFILES, cli

EXAMPLE = Path(__file__).resolve().parents[2] / 'examples/store'
TRACE = """
// Count calls even for equal values. Keep the native setter for test input.
const calls = new WeakMap();
const hit = node => calls.set(node, (calls.get(node) || 0) + 1);
function intercept(proto, key) {
  const descriptor = Object.getOwnPropertyDescriptor(proto, key);
  Object.defineProperty(proto, key, {...descriptor, set(value) {
    hit(this);
    descriptor.set.call(this, value);
  }});
  return descriptor.set;
}
const typeValue = intercept(HTMLInputElement.prototype, "value");
intercept(CharacterData.prototype, "data");
const attribute = Element.prototype.setAttribute;
Element.prototype.setAttribute = function(key, value) {
  if (key === "data-query") hit(this);
  return attribute.call(this, key, value);
};
const realStore = nxStore;
const observed = [];
nxStore = (initial, plan) => {
  const record = {actions:0, changes:0, evaluations:[0,0,0], notifications:[0,0,0], active:new Set(), seen:[], order:[]};
  observed.push(record);
  const store = realStore(initial, plan.map(([key, project, deps], i) =>
    [key, s => { record.evaluations[i]++; return project(s); }, deps]));
  const keys = plan.map(p => p[0]);
  record.snapshot = () => [store.snapshot(keys[0]), store.snapshot(keys[1]).map(row => row[0]), store.snapshot(keys[2])];
  const select = store.select, dispatch = store.dispatch;
  store.dispatch = (reduce, action) => {
    record.actions++;
    record.replay ??= () => dispatch(reduce, action);
    const before = store.snapshot(keys[0]);
    dispatch(reduce, action);
    if (before !== store.snapshot(keys[0])) record.changes++;
  };
  store.select = key => ({subscribe(owner, send) {
    const entry = {calls:0};
    record.active.add(entry);
    owner.off.push(() => record.active.delete(entry));
    const i = keys.indexOf(key);
    select(key).subscribe(owner, value => {
      entry.calls++;
      record.order.push([[...record.active].indexOf(entry), nxPending.size > 0]);
      if (!owner.live) throw Error("stale subscriber");
      if (owner.children.length || owner.host.id) {
        record.notifications[i]++;
        if (!i) record.seen.push(record.snapshot());
      }
      send(value);
    });
  }});
  return store;
};
"""
CHECK = 'if (!window.finished) throw Error("Store checks incomplete");'


def nullable_model(work):
    folder = work / 'features/search'
    model = folder / 'search-model.nx'
    model.write_text("import { City } from './city.nx';\n" +
                     model.read_text().replace('  query:', '  destination?: City;\n'
                                               '  tags: List<string> = new List<string>();\n  query:'))
    state = folder / 'search-state.nx'
    old = state.read_text()
    assert 'ctx.setState(patch({ query: action.value }));' in old and 'return model.query;' in old
    source = old.replace('ctx.setState(patch({ query: action.value }));', '''let copy = ctx.getState();
    copy.tags.add("private");
    if (action.value == "clear") {
      ctx.setState(patch({ destination: null }));
    } else {
      if (ctx.getState().destination != null) {
        ctx.setState(patch({ query: action.value }));
        ctx.setState(patch({ destination: patch({ name: action.value }) }));
      } else {
        ctx.setState(patch({ destination: new City { id: 7, name: action.value } }));
      }
    }
    if (copy.destination != null) {
      if (copy.destination.name == action.value) { ctx.setState(patch({ query: "not detached" })); }
    }''').replace('return model.query;', '''let result = "lost id";
    if (model.tags.length() != 0) { return "shared list"; }
    if (model.query == "not detached") { return "shared value"; }
    if (model.destination == null) {
      result = "empty";
    } else {
      if (model.destination.id == 7) { result = model.destination.name; }
    }
    return result;''')
    state.write_text(source)
    return source


def nullable(sdk, chrome, work, server, run):
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns('out', '.naxus'))
    nullable_model(work)
    for profile, flags in PROFILES:
        cli(sdk, work, 'build', *flags)
        run(chrome, server, work, profile, 'nullable Store and guarded patch', action=CHECK, after="""
{
  const input = document.querySelector("input");
  const result = document.querySelector("p");
  if (result.dataset.query !== "empty") throw Error("unexpected default");
  for (const [value, expected] of [["A","A"],["B","B"],["clear","empty"],["C","C"]]) {
    input.value = value;
    input.dispatchEvent(new Event("input"));
    await Promise.resolve();
    if (result.dataset.query !== expected) throw Error("incorrect destination " + result.dataset.query);
  }
  window.finished = true;
}
""")


def models(sdk, chrome, work, server, run):
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns('out', '.naxus'))
    folder = work / 'features/search'
    data = Path(__file__).parent / 'fixtures/store-model'
    for source in data.glob('*.nx'):
        shutil.copyfile(source, folder / source.name)
    page = folder / 'search-component.nx'
    page.write_text(page.read_text().replace('  onInit(): void {', '''  onInit(): void {
    this.search("first");
    let local = this.store.snapshot(SearchState.rows);
    local.add(new Profile {});
    this.store.snapshot(SearchState.tags);
    let profile = this.store.snapshot(SearchState.current);
    profile.name = "detached";
    profile.tags.add("private");''').replace(
        "import { City }", "import { Profile } from './profile.nx';\nimport { City }"))
    before = """
const original = nxStore;
let captured;
nxStore = (initial,plan) => {
  let failure = false;
  const store = original(initial,plan.map(([key, project, inputs]) =>
    [key, s => { if (failure) throw Error("selector"); return project(s); }, inputs]));
  const dispatch = store.dispatch;
  store.dispatch = (reduce, action) => {
    captured = {store, keys:plan.map(p=>p[0]), failProjection: flag => failure=flag,
      send: (name, fail) => dispatch((s,a) => { reduce(s,a); if (fail) throw Error("action"); },[name])};
    return dispatch(reduce, action);
  };
  return store;
};
"""
    for profile, flags in PROFILES:
        cli(sdk, work, 'build', *flags)
        run(chrome, server, work, profile, 'nested model and transactional list patches',
            action=CHECK, before=before, after=(data / 'check.js').read_text())


def verify(sdk, chrome, work, server, run):
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns('out', '.naxus'))
    page = work / 'index.html'
    page.write_text(page.read_text().replace('</main>', '</main><main id="other"></main>'))
    entry = work / 'main.nx'
    entry.write_text(entry.read_text().replace('return 0.0;', 'this.ui.mount<SearchComponent>("other"); this.ui.unmount("absent"); return 0.0;'))
    folder = work / 'features/search'
    saved = None
    for profile, flags in PROFILES:
        cli(sdk, work, 'build', *flags)
        path = work / 'out' / profile / 'main.mjs'
        js = path.read_bytes()
        assert saved is None or saved == js
        saved = js
        assert b'window.finished' not in js and b'observed' not in js
        assert list(path.parent.rglob('*.mjs')) == [path]
        run(chrome, server, work, profile, 'scoped Store', action=CHECK, observe=OBSERVE,
            before=TRACE, after=(folder / 'store.test.js').read_text())
        run(chrome, server, work, profile, 'city identity and delivery order', action=CHECK,
            observe=OBSERVE, before=TRACE, after=(folder / 'city.test.js').read_text())
    source = folder / 'search-state.nx'
    source.write_text(source.read_text().replace('@Scoped(SearchScope)', ''))
    cli(sdk, work, 'build')
    run(chrome, server, work, 'debug', 'app Store', action=CHECK, observe=OBSERVE, after="""
{
  const input = document.querySelector("input");
  input.value = "京";
  input.dispatchEvent(new Event("input"));
  await Promise.resolve();
  const shared = document.getElementById("other");
  if (shared.querySelector("input").value !== "京" ||
      shared.querySelector("p").dataset.query !== "京" ||
      shared.querySelectorAll("p")[1].textContent !== "検索結果 2 件") throw Error("stale shared view");
  nxUnmount("search");
  nxMount("search");
  for (const id of ["search", "other"]) {
    window.trace.length = 0;
    document.getElementById(id).querySelector("button").click();
    if (JSON.stringify(window.trace) !== '["京","2"]') throw Error("lost shared state");
    nxUnmount(id);
  }
  window.finished = true;
}
""")
    # A child's onInit runs after the parent has created its fixed nodes.
    child = folder / 'search-input-component.nx'
    original_child = child.read_text()
    child.write_text("import { SetQuery } from './set-query.nx';\n" + original_child.replace(
        'onInit(): void {', 'onInit(): void { this.store.dispatch(new SetQuery { value: "大阪" });'))
    cli(sdk, work, 'build')
    run(chrome, server, work, 'debug', 'child dispatch during mount', action=CHECK, observe=OBSERVE, after="""
{
  await Promise.resolve();
  const root = document.getElementById("search");
  if (root.querySelector("input").value !== "大阪" || root.querySelector("p").dataset.query !== "大阪" ||
      root.querySelectorAll("p")[1].textContent !== "検索結果 1 件") throw Error("stale parent");
  nxUnmount("search");
  nxUnmount("other");
  window.finished = true;
}
""")
    child.write_text(original_child)
    # Add an application-wide State next to the screen-local one. Both
    # consume SetQuery; each dispatch must reach exactly its typed receiver.
    source.write_text((EXAMPLE / 'features/search/search-state.nx').read_text())
    original_entry = entry.read_bytes()
    (folder / 'history-model.nx').write_text('struct HistoryModel { last: string = ""; saves: int = 0; }\n')
    (folder / 'history.nx').write_text("""import { State } from '@naxus/store/state';
import { Action } from '@naxus/store/action';
import { Selector } from '@naxus/store/selector';
import { SetQuery } from './set-query.nx';
import { HistoryModel } from './history-model.nx';
@State(HistoryModel)
class History {
  @Action(SetQuery)
  save(ctx: StateContext<HistoryModel>, action: SetQuery): void {
    ctx.setState(patch({ last: action.value }));
    ctx.setState(patch({ saves: ctx.getState().saves + 1 }));
  }
  @Selector()
  width(model: HistoryModel): int { return this.recent().length(); }
  @Selector()
  recent(model: HistoryModel): string { return model.last; }
  @Selector()
  total(model: HistoryModel): int { return model.saves; }
}
""")
    parent = folder / 'search-component.nx'
    parent.write_text("import { History } from './history.nx';\n" + parent.read_text()
                      .replace('constructor(', 'constructor(private history: Store<History>, ')
                      .replace('  onInit()', '''  save(): void {
    this.history.dispatch(new SetQuery { value: this.store.snapshot(SearchState.keyword) });
  }

  audit(): void {
    console.log(this.history.snapshot(History.recent));
    console.log(this.history.snapshot(History.width));
    console.log(this.history.snapshot(History.total));
    console.log(this.store.snapshot(SearchState.keyword));
  }

  onInit()'''))
    html = folder / 'search.html'
    html.write_text(html.read_text() + '<button (click)="save()">save</button><button (click)="audit()">audit</button>')
    cli(sdk, work, 'build')
    assert entry.read_bytes() == original_entry
    run(chrome, server, work, 'debug', 'two typed Store targets', action=CHECK, observe=OBSERVE, after="""
{
  const a = document.getElementById("search"), b = document.getElementById("other");
  const audit = (root, expected) => {
    window.trace.length = 0;
    root.lastElementChild.click();
    if (JSON.stringify(window.trace) !== JSON.stringify(expected)) throw Error(JSON.stringify(window.trace));
  };
  const input = a.querySelector("input");
  input.value = "京𠮷";
  input.dispatchEvent(new Event("input"));
  audit(a, ["","0","0","京𠮷"]);
  audit(b, ["","0","0",""]);
  a.lastElementChild.previousElementSibling.click();
  audit(b, ["京𠮷","2","1",""]);
  a.lastElementChild.previousElementSibling.click();
  audit(a, ["京𠮷","2","2","京𠮷"]);
  b.lastElementChild.previousElementSibling.click();
  audit(a, ["","0","3","京𠮷"]);
  nxUnmount("search");
  nxUnmount("other");
  window.finished = true;
}
""")
