"""Resolve typed Stores from the feature alone. Check diagnostics and overlays."""
import shutil
import subprocess
from js_browser import cli
from store_browser import EXAMPLE, nullable_model


def verify(sdk, work, editor=True):
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns('out', '.naxus'))
    folder = work / 'features/search'
    entry = work / 'main.nx'
    app = entry.read_bytes()
    assert app == (EXAMPLE.parent / 'components/main.nx').read_bytes()
    parent = folder / 'search-component.nx'
    state = folder / 'search-state.nx'
    child = folder / 'search-input-component.nx'
    cli(sdk, work, 'check')
    cli(sdk, work, 'build')
    js = work / 'out/debug/main.mjs'
    saved = js.read_bytes()
    cases = [
        (parent, 'this.results = cities;', 'this.results = this.count;', 'assignment type mismatch'),
        (parent, 'this.results = cities;', 'let copy = new List<City> {}; copy = cities;',
         'unsupported collection assignment'),
        (parent, 'value: value', 'value: 1', 'field type mismatch'),
        (parent, 'new SetQuery { value: value }', 'new City { id: 1, name: value }', 'no Action handler'),
        (parent, 'Store<SearchState>', 'Store<City>', 'expected Store<T>'),
        (parent, 'Store<SearchState>', 'Store<Unknown>', 'expected Store<T>'),
        (parent, 'Store<SearchState>', 'Store', 'expected Store<T>'),
        (parent, 'Store<SearchState>', 'SearchState', 'inject Store<SearchState>'),
        (parent, 'SearchState.results', 'City.results', 'expected Selector reference'),
        (parent, 'SearchState.results', 'SearchState.setQuery', 'expected Selector reference'),
        (parent, 'SearchState.keyword', 'SearchState.unknown', 'expected Selector reference'),
        (parent, 'this.showQuery(q)', 'this.showCount(q)', '期待 Int、いま String'),
        (parent, 'scope: SearchScope,', '', 'missing DI scope'),
        (child, 'subscribe(this,', 'subscribe(n,', 'expected component owner'),
        (child, 'this.store.snapshot(SearchState.keyword)', 'this.store.snapshot(SearchState.absent)', 'expected Selector reference'),
        (state, '@State(SearchModel)', '@State(1)', 'struct model'),
        (state, '@State(SearchModel)', '@State()', 'expected @State(Model)'),
        (state, '@State(SearchModel)', '@State(City)', 'empty initializer'),
        (state, 'StateContext<SearchModel>', 'StateContext<City>', 'expected Action'),
        (state, 'ctx.setState(patch({ query: action.value }));', 'this.query = action.value;', 'model'),
        (state, 'ctx.setState(patch({ query: action.value }));', 'ctx.getState().query = action.value;', 'local copy'),
        (state, 'ctx.setState(patch({ query: action.value }));', 'let alias = this;', 'cannot escape'),
        (state, 'ctx.setState(patch({ query: action.value }));', 'let local = ctx;', 'cannot escape'),
        (state, 'query: action.value', 'absent: action.value', 'invalid State patch'),
        (state, 'query: action.value', 'query: action.value, query: ""', 'invalid State patch'),
        (state, 'query: action.value', 'query: 1', 'assignment type mismatch'),
        (state, '@Action(SetQuery)', '@Action(City)', 'matching struct'),
        (state, '  @Selector()', '  @Action(SetQuery)\n  duplicate(ctx: StateContext<SearchModel>, a: SetQuery): void {}\n  @Selector()', 'ambiguous Action'),
        (state, 'count(model: SearchModel): int', 'count(n: int): int', 'expected Selector'),
        (state, 'count(model: SearchModel): int', 'count(model: SearchModel): string', 'expected string result'),
        (state, 'return model.query;', 'model.query = ""; return model.query;', 'cannot mutate'),
        (state, 'return model.query;', 'console.log(model.query); return model.query;', 'side effect'),
        (state, 'return model.query;', 'return this.keyword();', 'cyclic Selector'),
        (state, 'return model.query;', 'return this.unknown();', 'Selector dependency'),
    ]

    def reject(reason):
        message = cli(sdk, work, 'check', fail=True)
        assert cli(sdk, work, 'build', fail=True) == message
        assert reason in message, (reason, message)
        assert js.read_bytes() == saved
        return message

    for file, old, new, reason in cases:
        original = file.read_text()
        assert old in original
        file.write_text(original.replace(old, new, 1))
        message = reject(reason)
        assert str(file) in message, (file, message)
        file.write_text(original)

    # A second state receives the same action type. No selector is needed
    # at this call site, and a bare import must not register an instance.
    extra = folder / 'history.nx'
    (folder / 'history-model.nx').write_text('struct HistoryModel { last: string = ""; id: i64 = 9007199254740993; seq: i32 = 2147483647; }\n')
    history = """import { State } from '@naxus/store/state';
import { Action } from '@naxus/store/action';
import { SetQuery } from './set-query.nx';
import { HistoryModel } from './history-model.nx';
@State(HistoryModel)
class History {
  @Action(SetQuery)
  save(ctx: StateContext<HistoryModel>, action: SetQuery): void { ctx.setState(patch({ last: action.value })); }
}
"""
    extra.write_text(history)
    original = parent.read_text()
    imported = "import { History } from './history.nx';\n" + original
    parent.write_text(imported)
    cli(sdk, work, 'build')
    assert js.read_bytes().count(b'= nxStore(') == 1
    parent.write_text(imported.replace('constructor(', 'constructor(private history: Store<History>, ')
                      .replace('this.store.dispatch', 'this.history.dispatch(new SetQuery { value: value }); this.store.dispatch'))
    cli(sdk, work, 'build')
    saved = js.read_bytes()
    assert saved.count(b'= nxStore(') == 2 and entry.read_bytes() == app
    assert b'9007199254740993n' in saved and b'2147483647' in saved and b'2147483647n' not in saved
    extra.write_text("import { Store } from '@naxus/store/store';\nimport { SearchState } from './search-state.nx';\n"
                     + history.replace('class History {', 'class History { constructor(private short: Store<SearchState>) {}'))
    reject('missing DI scope')
    old = state.read_text()
    state.write_text("import { History } from './history.nx';\n" + old)
    reject('import cycle')
    state.write_text(old)
    extra.write_text(history)
    parent.write_text(original)
    cli(sdk, work, 'check')
    if editor:
        overlay = work / 'buffer'
        for binary in ('naxus', 'naxus-editor'):
            for valid in (True, False, True):
                overlay.write_text(old if valid else old.replace('return model.query;', 'return this.keyword();'))
                result = subprocess.run([sdk / 'bin' / binary, 'editor', parent, 'diagnostics', '0', state, overlay],
                                        cwd=work, capture_output=True, text=True, timeout=15)
                assert result.returncode == int(not valid), result
                assert ('cyclic Selector' in result.stdout) == (not valid), result
    source = nullable_model(work)
    cli(sdk, work, 'build')
    saved = js.read_bytes()
    write = 'ctx.setState(patch({ destination: patch({ name: action.value }) }));'
    for old, new, reason in (
        ('ctx.getState().destination != null', 'ctx.getState().destination == null', 'invalid State patch'),
        ('ctx.getState().destination != null', 'action.value != ""', 'invalid State patch'),
        ('ctx.getState().destination != null', 'copy.destination != null', 'invalid State patch'),
        (write, 'ctx.setState(patch({ destination: null })); ' + write, 'invalid State patch'),
        ('model.destination == null', 'model.destination != null', 'check nullable State field'),
        ('model.destination == null', 'model.query == ""', 'check nullable State field'),
    ):
        assert old in source
        invalid = source.replace(old, new, 1)
        state.write_text(invalid)
        reject(reason)
        state.write_text(source)
        if editor:
            for binary in ('naxus', 'naxus-editor'):
                for valid in (False, True):
                    overlay.write_text(source if valid else invalid)
                    result = subprocess.run([sdk / 'bin' / binary, 'editor', parent, 'diagnostics', '0', state, overlay],
                                            cwd=work, capture_output=True, text=True, timeout=15)
                    assert result.returncode == int(not valid), result
                    assert (reason in result.stdout) == (not valid), result
    print(f'Store: {len(cases)} paired failures, six nullable guards, dispatch-only, no App edits, DI lifetime, cycle and recovery passed')
