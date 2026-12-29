"""Use identical HTML and submit handlers with a local and Store-backed model."""
from contextlib import contextmanager
from pathlib import Path
import runpy
import shutil
from tempfile import TemporaryDirectory
from js_browser import PROFILES, cli

EXAMPLE = Path(__file__).resolve().parents[2] / 'examples/forms'
DISABLED = Path(__file__).parent / 'fixtures/forms-disabled'
IME = Path(__file__).parent / 'fixtures/forms-ime'
TRACE = """
let dispatches = 0, external, snapshot, subscriber;
const originalConnect = typeof nxConnect === 'function' && nxConnect;
if (originalConnect) nxConnect = (owner, group, store, selector, action) => {
  if (!store.patch) throw Error("missed inverse Action/Selector");
  snapshot = () => store.snapshot(selector);
  subscriber = callback => store.select(selector).subscribe(owner, callback);
  const dispatch = store.dispatch;
  store.dispatch = (...args) => { dispatches++; dispatch(...args); };
  external = value => dispatch(action, value);
  originalConnect(owner, group, store, selector, action);
};
const originalGroup = nxGroup;
const saved = [];
nxGroup = (owner, node, group, save) => originalGroup(owner, node, group, value => {
  saved.push(value);
  save(value);
});
"""


def unlink_store(html, source):
    html.write_text(html.read_text().replace(' [storeForm]="ProfileState.editForm"', ''))
    source.write_text(''.join(line for line in source.read_text().splitlines(True)
                              if 'Store' not in line and 'ProfileState' not in line))


def verify(sdk, chrome, work, server, run):
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns('out', '.naxus'))
    folder = work / 'features/profile'
    html = folder / 'profile.html'
    source = folder / 'profile-component.nx'
    # An Action that normalizes values and a second projection must keep
    # the transactional path. Both roots share the App Store.
    entry = work / 'main.nx'
    page = work / 'index.html'
    state = folder / 'profile-state.nx'
    initial = [p.read_text() for p in (entry, page, state, source, html)]
    entry.write_text(initial[0].replace('return 0.0;', 'this.ui.mount<ProfileComponent>("other"); return 0.0;'))
    page.write_text(initial[1].replace('</main>', '</main><main id="other"></main>'))
    state.write_text(initial[2].replace('ctx.setState(patch({ title: value.name }));', '''ctx.setState(patch({ title: value.name }));
    if (value.name == "大阪市") { ctx.setState(patch({ title: "大阪" })); }''').replace('  @Action', '''  @Selector()
  count(model: ProfileModel): int {
    if (model.title == "東京") { return 1; }
    if (model.title == "大阪") { return 1; }
    return 0;
  }

  @Action'''))
    source.write_text(initial[3].replace('  save(value:', '''  total: int = 0;
  onInit(): void {
    this.store.select(ProfileState.count).subscribe(this, n => this.record(n));
  }
  record(n: int): void { this.total = n; }
  save(value:'''))
    html.write_text(initial[4] + '<output>{{ total }}</output>')
    cli(sdk, work, 'build', '--release')
    fallback = (work / 'out/release/main.mjs').read_text()
    assert 'function nxStore(' in fallback and 'nxProductStore' not in fallback
    run(chrome, server, work, 'release', 'two roots, normalization and unchanged count',
        action='if (!window.finished) throw Error("Store fallback incomplete");',
        after=(folder / 'shared.test.js').read_text())
    for path, original in zip((entry, page, state, source, html), initial):
        path.write_text(original)
    for linked in (True, False):
        if not linked:
            unlink_store(html, source)
        previous = None
        for profile, flags in PROFILES:
            cli(sdk, work, 'build', *flags)
            path = work / 'out' / profile / 'main.mjs'
            js = path.read_bytes()
            assert previous is None or js == previous
            previous = js
            assert (b'function nxProductStore(' in js) == linked
            assert b'function nxStore(' not in js
            assert list(path.parent.rglob('*.mjs')) == [path]
            run(chrome, server, work, profile, 'Store forms' if linked else 'local forms',
                action='if (!window.finished) throw Error("forms checks incomplete");',
                before=TRACE, after=(folder / 'forms.test.js').read_text())
    disabled(sdk, chrome, work.parent / "disabled", server, run)
    recovery(sdk, chrome, work.parent / "recovery", server, run)
    ime(sdk, chrome, work.parent / "ime")
    valid = html.read_text()
    for old, new, error in [
        ('[(value)]="query"', '[(value)]="agree"', 'expected string'),
        ('[(value)]="query"', '[(value)]="query" [value]="query"', 'duplicate form binding'),
        ('[(value)]="query"', '[(value)]="query + query"', 'writable component field'),
        ('[(checked)]', '[(value)]', 'unsupported two-way'),
        ('formControlName="name"', 'formControlName="missing"', 'unknown field'),
        ('save($event)', 'save(query)', 'expected Profile'),
    ]:
        html.write_text(valid.replace(old, new))
        output = cli(sdk, work, 'check', fail=True)
        assert 'profile.html' in output and error in output, output
    html.write_text(valid)
    cli(sdk, work, 'check')


def configurations(sdk, work, fixture):
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns('out', '.naxus'))
    folder = work / 'features/profile'
    for name in ('profile-component.nx', 'profile.html'):
        shutil.copyfile(fixture / name, folder / name)
    for mode in ('Store', 'local'):
        if mode == 'local':
            unlink_store(folder / 'profile.html', folder / 'profile-component.nx')
        cli(sdk, work, 'check')
        for profile, flags in PROFILES:
            cli(sdk, work, 'build', *flags)
            js = (work / 'out' / profile / 'main.mjs').read_bytes()
            assert (b'function nxConnect(' in js) == (mode == 'Store')
            yield mode, profile


def disabled(sdk, chrome, work, server, run):
    for mode, profile in configurations(sdk, work, DISABLED):
        public_disabled(chrome, work, server, profile)
        print(profile, mode, 'public disabled bindings passed')
        run(chrome, server, work, profile, mode + ' internal disabled controls',
            action='if (!window.finished) throw Error("disabled checks incomplete");',
            before=TRACE, after=(DISABLED / 'runtime.test.js').read_text())
        run(chrome, server, work, profile, mode + ' disabled ownership and lifetime',
            action='if (!window.finished) throw Error("ownership checks incomplete");',
            after=(DISABLED / 'structure.test.js').read_text())


@contextmanager
def public_page(chrome, work, server, profile):
    # Serve the unmodified SDK output. Only the template and DOM are observable.
    dev = runpy.run_path(str(Path(__file__).with_name('test-dev.py')))
    page = (work / 'index.html').read_text().replace('/debug/', f'/{profile}/')
    url = f'/out/{profile}/main.mjs'
    server.files = {'/': ('text/html', page.encode()), url: ('text/javascript', (work / url[1:]).read_bytes())}
    with TemporaryDirectory() as tmp, dev['tab'](chrome, tmp, f'http://127.0.0.1:{server.server_port}/',
                                                commands=True) as (ev, command):
        dev['until'](lambda: ev('!!document.querySelector("textarea")'))
        ev('window.find = s => document.querySelector(s)')
        yield ev, command


def public_disabled(chrome, work, server, profile):
    with public_page(chrome, work, server, profile) as (ev, command):
        def click(*ids):
            for key in ids:
                ev(f'find("#{key}").click()')

        def state(parent, name, invalid, note):
            expected = ' '.join(str(v).lower() for v in (parent, name, invalid, note))
            actual = ev('[find("#status").textContent, find("input").disabled, '
                        'find("button[type=submit]").disabled, find("textarea").disabled]')
            assert actual == [expected, name, invalid, note], actual

        def type_text(selector, text):
            ev(f'find("{selector}").focus()')
            assert ev(f'document.activeElement === find("{selector}")')
            assert 'result' in command('Input.insertText', text=text)

        state(False, False, True, False)
        click('lock', 'pin', 'unpin')
        state(False, False, True, True)
        click('unlock', 'pin', 'lock', 'unpin', 'hide', 'show')
        state(False, False, True, True)
        ev('find("textarea").focus()')
        assert ev('document.activeElement !== find("textarea") && find("#note-value").textContent === "初期値"')
        click('unlock')
        type_text('input', '東京')
        click('pause', 'pause', 'hide', 'show')
        state(True, True, False, False)
        ev('find("input").focus(); find("form").requestSubmit()')
        assert ev('document.activeElement !== find("input") && find("#result").textContent === "0:"')
        click('pin', 'resume', 'resume', 'unlock')
        state(False, True, False, True)
        ev('find("form").requestSubmit()')
        assert ev('find("#result").textContent === "1:東京" && find("#name-value").textContent === "東京"')
        click('unpin')
        state(False, False, False, False)
        ev('find("input").select()')
        type_text('input', '大阪')
        assert ev('find("#name-value").textContent === "大阪"')
        ev('find("input").select()')
        assert 'result' in command('Input.imeSetComposition', text='おお', selectionStart=0, selectionEnd=2)
        assert ev('find("input").value === "おお" && find("#name-value").textContent === "大阪"')
        click('pause')
        state(True, True, False, False)
        assert ev('find("input").value === "大阪"')
        click('resume', 'hide', 'show')
        state(False, False, False, False)
        ev('find("form").requestSubmit()')
        assert ev('find("#result").textContent === "2:大阪"')


def recovery(sdk, chrome, work, server, run):
    for mode, profile in configurations(sdk, work, IME):
        with public_page(chrome, work, server, profile) as (ev, command):
            public_recovery(ev, command)
        print(profile, mode, 'Chrome IME recovery passed')
        run(chrome, server, work, profile, mode + ' IME transitions and synthetic events',
            action='if (!window.finished) throw Error("IME checks incomplete");',
            before=TRACE, after=(IME / 'transitions.test.js').read_text() + (IME / 'runtime.test.js').read_text())


def public_recovery(ev, command):
    # Use code-driven clicks so the button cannot finish composition on mousedown.
    ev('window.click = id => find("#" + id).click(); window.ends = 0; '
       'document.addEventListener("compositionend", () => ends++)')
    saves = 0
    for field, output, reset, disable, enable, initial in (
            ('input', 'name', 'reset', 'pause', 'resume', '東京'),
            ('textarea', 'note', 'clear', 'lock', 'unlock', '初期値')):
        for operation in (disable, reset):
            for blur in (True, False):
                case = field, operation, blur
                ev(f'click("reset"); click("load"); click("clear"); window.box = find("{field}"); '
                   f'window.model = find("#{output}"); ends = 0; box.focus(); box.select()')
                assert 'result' in command('Input.imeSetComposition', text='とう', selectionStart=0, selectionEnd=2)
                assert ev('[box.value, model.textContent]') == ['とう', initial], case
                if field == 'input':
                    ev('find("form").requestSubmit()')
                    assert ev('find("#result").textContent.split(":")[0]') == str(saves), case
                ev(f'click("{operation}")')
                if operation == disable:
                    assert ev('box.disabled && box.value === model.textContent'), case
                    ev(f'click("{enable}")')
                elif field == 'input':
                    assert ev('find("#flags").textContent') == 'false false required', case
                    ev('find("select").value="13"; find("select").dispatchEvent(new Event("change"))')
                expected = '' if operation == 'reset' else initial
                assert ev('[box.value, model.textContent, box.disabled]') == [expected, expected, False], case
                # Disabling a focused element may itself move focus.
                if operation == reset:
                    assert ev('box === document.activeElement'), case
                if blur:
                    ev('box.focus(); box.blur()')
                ev('box.focus(); box.select()')
                assert ev(f'box === find("{field}") && box === document.activeElement'), case
                for char, value in (('a', 'a'), ('b', 'ab')):
                    assert 'result' in command('Input.insertText', text=char)
                    actual = ev('[box.value, model.textContent, ends]')
                    assert actual == [value, value, 0], (case, actual)
                    if field == 'input':
                        flags = ev('find("#flags").textContent.trim().split(" ")')
                        assert flags == ['true', str(blur).lower()] + (['minLength'] if char == 'a' else []), (case, flags)
                        assert ev('find("button").disabled') == (char == 'a'), case
                    else:
                        assert ev('find("#note-flags").textContent') == 'true ' + str(blur).lower(), case
                if field == 'input':
                    ev('find("button").click()')
                    saves += 1
                    assert ev('find("#result").textContent') == f'{saves}:ab', case

            # No intervening plain input or matching end. The next IME session
            # must keep its own draft and commit normally on this same node.
            ev('ends = 0; box.focus(); box.select()')
            assert 'result' in command('Input.imeSetComposition', text='とう', selectionStart=0, selectionEnd=2)
            ev(f'click("{operation}")')
            if operation == disable:
                ev(f'click("{enable}")')
            ev('box.focus(); box.select()')
            previous = ev('model.textContent')
            assert 'result' in command('Input.imeSetComposition', text='おお', selectionStart=0, selectionEnd=2)
            assert ev('[box.value, model.textContent, ends]') == ['おお', previous, 0], (field, operation)
            assert 'result' in command('Input.insertText', text='大阪')
            assert ev('[box.value, model.textContent, ends]') == ['大阪', '大阪', 1], (field, operation)


def ime(sdk, chrome, work):
    # Exercise the real IME protocol on compiled, keyed child controls.
    from store_browser import EXAMPLE as search
    dev = runpy.run_path(str(Path(__file__).with_name('test-dev.py')))
    shutil.copytree(search, work, ignore=shutil.ignore_patterns('out', '.naxus'))
    folder = work / 'features/search'
    (folder / 'search.html').write_text('''@if (count > 0) {
      @for (city of results; track city.id) {
        <app-search-input [(value)]="query"></app-search-input>
      }
    }''')
    component = folder / 'search-input-component.nx'
    component.write_text(component.read_text().replace('searched', 'valueChange').replace(
        '  count: int', '  note: FormControl<string> = new FormControl<string>("");\n  count: int'))
    child = folder / 'search-input.html'
    child.write_text('<input [(value)]="value">')
    assert 'writable component field' in cli(sdk, work, 'check', fail=True)
    child.write_text('<input [value]="value" (valueChange)="change($event)"><textarea [formControl]="note"></textarea>')
    cli(sdk, work, 'build', '--release')
    app = (work / 'out/release/main.mjs').read_text()
    script = """
    const root = nxRoots.get("search");
    const field = Object.keys(root).find(k=>Array.isArray(root[k]) && /^v/.test(k));
    const count = Object.keys(root).find(k=>root[k]===3n);
    const [a,b,c] = root[field];
    const fields = () => [...document.querySelectorAll("textarea")];
    const box = fields()[2];
    const edit = (node,text) => { node.value=text;node.dispatchEvent(new Event("input")); };
    const first = document.querySelector("input");
    edit(first,"大阪");
    await Promise.resolve();
    if (![...document.querySelectorAll("input")].every(el=>el.value==="大阪")) throw Error("child two-way");
    let calls = 0;
    const editControl = NxControl.prototype.edit;
    NxControl.prototype.edit = function(value) { calls++; editControl.call(this,value); };
    window.rotate = () => {root[field]=[c,a,b];nxInvalidate(root)};
    window.state = () => [box===document.activeElement, box.value, calls, fields().indexOf(box)];
    window.removeRow = () => {root[field]=[a,b];nxInvalidate(root)};
    window.recreate = () => {edit(box,"stale"); root[field]=[c,a,b];nxInvalidate(root)};
    window.branch = n => {root[count]=BigInt(n);nxInvalidate(root)};
    window.check = () => [calls,fields().length,fields()[0]?.value??"",box.isConnected];
    box.focus();
    """
    for native in (True, False):
        page = work / 'ime.html'
        fallback = '' if native else 'Element.prototype.moveBefore=undefined;'
        page.write_text('<meta charset=utf-8><main id="search"></main><script>onerror=m=>window.failed=m</script><script type=module>'
                        + fallback + app + script + '</script>')
        with dev['tab'](chrome, work / ('chrome-' + str(native)), page.as_uri(), commands=True) as (ev, command):
            dev['until'](lambda: ev('!!window.state || !!window.failed'))
            assert not ev("window.failed"), ev("window.failed")
            assert 'result' in command('Input.imeSetComposition', text='とう', selectionStart=0, selectionEnd=2)
            assert ev('state()') == [True, 'とう', 0, 2], ev('state()')
            ev('rotate()')
            assert ev('state()') == [True, 'とう', 0, 0], ev('state()')
            assert 'result' in command('Input.insertText', text='東京')
            assert ev('state()') == [True, '東京', 1, 0], ev('state()')
            ev('removeRow()')
            ev('recreate()')
            assert ev('check()') == [1, 3, '', False], ev('check()')
            ev('branch(0)')
            assert ev('check()') == [1, 0, '', False]
            ev('branch(3)')
            assert ev('check()') == [1, 3, '', False]
        print('Form IME, child two-way, keyed reorder, disposal and recreation passed, native:', native)
