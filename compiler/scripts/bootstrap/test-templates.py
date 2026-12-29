"""External component templates through the self-hosted CLI and editor."""
from pathlib import Path
import shutil
import subprocess
import sys
import component_diagnostics
import store_diagnostics
from tempfile import TemporaryDirectory


def verify(sdk, work):
    source = Path(__file__).resolve().parents[2] / 'examples/templates'
    shutil.copytree(source, work, ignore=shutil.ignore_patterns('out', '.naxus'))
    folder = work / 'features/search'
    page = folder / 'search-component.nx'
    html = folder / 'search.html'
    template = html.read_text()
    component = page.read_text()

    def run(*args, ok=True, binary='naxus'):
        result = subprocess.run([sdk / 'bin' / binary, *args], cwd=work, capture_output=True,
                                text=True, timeout=20)
        assert result.returncode == (0 if ok else 1), (args, result)
        return result.stdout

    run('check')
    run('build')
    run('build', '--release')
    js = work / 'out/debug/main.mjs'
    saved = js.read_bytes()
    assert saved == (work / 'out/release/main.mjs').read_bytes()
    for marker in (b'search.html', b'keyword', b'querySelector', b'__naxus'):
        assert marker not in saved
    prefix = '<p>京𠮷 {{ query }}</p>\r\n'
    cases = [
        ('<p>京𠮷 {{ query }} / {{ qurey }}</p>', 'qurey', 'unknown name'),
        ('{{ results }}', 'results', 'cannot display'),
        ('<p [attr.data-query]="count"></p>', 'count', 'expected string, got int'),
        ('<p [attr.onclick]="query"></p>', 'onclick', 'unknown attribute'),
        ('<p onclick="clear()"></p>', 'onclick', 'unknown attribute'),
        ('<input [value]="count">', 'count', 'expected string, got int'),
        ('<p [value]="query"></p>', 'value', 'unknown property'),
        ('<input [checked]="query">', 'query', 'expected boolean'),
        ('<input (clik)="clear()">', 'clik', 'unknown event'),
        ('<button (input)="clear()"></button>', 'input', 'unknown event'),
        ('<button (click)="missing()"></button>', 'missing', 'unknown handler'),
        ('<input (input)="search()">', 'search', 'missing argument'),
        ('<input (input)="search(count)">', 'count', 'expected string, got int'),
        ('<button (click)="clear(count)"></button>', 'count', 'unexpected argument'),
        ('<input (input)="search(query); clear()">', ';', 'expected one handler'),
        ('<input #field (input)="search(field.bad)">', 'bad', 'unknown field'),
        ('{{ $event }}', '$event', 'only available in events'),
        ('@for (city of results; ) {}', ')', 'expected track'),
        ('@else {}', 'else', 'expected @if'),
        ('@empty {}', 'empty', 'expected @for'),
        ('@if (count) { text }', 'count', 'expected boolean'),
        ('@for (city of count; track city) {}', 'count', 'expected List<T>'),
        ('@for (city of results; track city.id) { {{city.nmae}} }', 'nmae', 'unknown field'),
        ('@for (city of results; track city) {}', 'city) ', 'expected string or int key'),
        ('@for (row of results; track row.id) {} @empty { {{ row.name }} }', 'row.name', 'unknown name'),
        ('@if (true) { <input #local> } {{ local.value }}', 'local.value', 'unknown name'),
        ('<p>京</span>', 'span', 'expected closing tag'),
        ('<p [attr.title]=""></p>', '"></p>', 'expected binding expression'),
        ('<input [value]="query" [value]="query">', 'value]="query">', 'duplicate property'),
        ('{{ query() }}', '()', 'unexpected token'),
    ]
    for fragment, marker, reason in cases:
        html.write_bytes((prefix + fragment).encode())
        expected = f'{html}\n2\n{fragment.index(marker) + 1}\n'
        check = run('check', ok=False)
        assert expected in check and reason in check, (fragment, expected, check)
        assert run('build', ok=False) == check
        assert js.read_bytes() == saved
    html.unlink()
    assert 'template' in run('check', ok=False)
    html.write_text(template)
    run('check')
    run('build')
    assert js.read_bytes() == saved
    # Editor inputs must use the unsaved version, including UTF-16 surrogate pairs.
    overlay = work / 'overlay'
    for binary in ('naxus', 'naxus-editor'):
        for content, valid in [(template, True), (prefix + cases[0][0], False), (template, True)]:
            overlay.write_bytes(content.encode())
            msg = run('editor', page, 'diagnostics', '0', html, overlay, binary=binary, ok=valid)
            assert f'source\n{html}\n' in msg, msg
            if not valid:
                assert f'{html}\n2\n24\nunknown name qurey' in msg, msg
            assert html.read_text() == template
    for field, reason in [('template: "<p></p>"', 'inline templates are disabled'),
                          ('template: "", templateUrl: "./search.html"', 'inline templates are disabled'),
                          ('templateUrl: "./search.html", templateUrl: "./search.html"', 'duplicate'),
                          ('styleUrl: "./search.css"', 'missing templateUrl'),
                          ('templateUrl: 1', 'string literal')]:
        page.write_text(component.replace('templateUrl: "./search.html"', field))
        failure = run('check', ok=False)
        assert str(page) in failure and reason in failure, failure
        assert run('build', ok=False) == failure
    page.write_text(component.replace('query: string', 'private query: string'))
    assert 'unknown name query' in run('check', ok=False)
    page.write_text(component.replace('count: int = 0', 'count: int = "0"'))
    assert 'expected int' in run('check', ok=False)
    page.write_text(component.replace('  clear()', '  total(): int { return 1; }\n  clear()'))
    html.write_text('<button (click)="total()"></button>')
    assert 'must return void' in run('check', ok=False)
    page.write_text('import { InputEvent } from "@naxus/browser/input-event";\n'
                    'import { MouseEvent } from "@naxus/browser/mouse-event";\n' +
                    component.replace('  clear()', '''  typed(e: InputEvent): void { this.query = e.type; }
  clicked(e: MouseEvent): void {}
  clear()'''))
    html.write_text('''<input (input)="typed($event)" [disabled]="count > 0">
<button (click)="clicked($event)">Click</button>
<p [attr.aria-label]="query">{{ true }} {{ count }}</p>
@for (city of results; track city.id) { {{city.name}} } @empty { None }
<input (input)="search($event.type)">''')
    run('check')
    run('build')
    html.write_text('<button (click)="typed($event)"></button>')
    assert 'expected InputEvent, got MouseEvent' in run('check', ok=False)
    # A service consumes a value returned by a component. The
    # boolean field produces a checked inline layout, not a JS expression.
    (folder / 'edit.nx').write_text('struct Edit { changed: boolean; }')
    (folder / 'policy.nx').write_text("""import { Edit } from './edit.nx';
class Policy {
  mayDiscard(edit: Edit): boolean {
    if (edit.changed) { return false; }
    return true;
  }
}""")
    page.write_text("import { Edit } from './edit.nx';\nimport { Policy } from './policy.nx';\n" +
                    component.replace('  clear()', '''  constructor(private policy: Policy) {}
  edit(): Edit {
    if (this.query == "") { return new Edit { changed: false }; }
    return new Edit { changed: true };
  }
  discard(): void {
    if (this.policy.mayDiscard(this.edit())) { console.log("clean"); }
    else { console.log("changed"); }
  }
  clear()'''))
    html.write_text('<button (click)="discard()"></button>')
    entry = work / 'main.nx'
    entry.write_text(entry.read_text().replace('this.page.clear();',
                     'this.page.discard(); this.page.search("value"); this.page.discard();'))
    run('check')
    for profile, flags in [('debug', []), ('release', ['--release'])]:
        run('build', *flags)
        script = work / 'out' / profile / 'main.mjs'
        assert script.read_bytes() == js.read_bytes()
        result = subprocess.run(['node', script], cwd=work, capture_output=True, text=True, timeout=10, check=True)
        assert result.stdout == 'clean\nchanged\n', result
    print(f'Templates: {len(cases)} paired failure positions, metadata, typed events and overlay recovery passed')


if __name__ == '__main__':
    with TemporaryDirectory() as folder:
        verify(Path(sys.argv[1]).resolve(), Path(folder).resolve() / 'app')
        component_diagnostics.verify(Path(sys.argv[1]).resolve(), Path(folder).resolve() / 'components')
        store_diagnostics.verify(Path(sys.argv[1]).resolve(), Path(folder).resolve() / "store")
