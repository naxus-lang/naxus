"""Diagnostics and editor overlays for the component search slice."""
from pathlib import Path
import shutil
import subprocess
from js_browser import cli
from component_browser import EXAMPLE


def verify(sdk, work, editor=True):
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns('out', '.naxus'))
    folder = work / 'features/search'
    entry = work / 'main.nx'
    html = folder / 'search.html'
    parent = folder / 'search-component.nx'
    child = folder / 'search-input-component.nx'
    cli(sdk, work, 'check')
    cli(sdk, work, 'build')
    js = work / 'out/debug/main.mjs'
    saved = js.read_bytes()
    cases = [
        (html, '<app-search-input [value]="first" (searched)="searchFirst($event)"></app-search-input>',
         '<no-input></no-input>', 'no-input', 'unsupported element'),
        (html, '[value]="first"', '[name]="first"', 'app-search-input', 'missing required input'),
        (html, '[value]="first"', '[value]="123"', '123', 'expected string, got int'),
        (html, '[value]="first"', '[value]="first" [bad]="true"', 'bad', 'unknown input'),
        (html, '[value]="first"', '[value]="first" value="a"', 'value="a"', 'duplicate input'),
        (html, '(searched)', '(unknown)', 'unknown', 'unknown output'),
        (html, 'searchFirst($event)', 'absent($event)', 'absent', 'unknown handler'),
        (html, 'searchFirst($event)', 'searchFirst(true)', 'true', 'expected string, got boolean'),
        (html, '<h1>都市名検索</h1>', '<app-search></app-search>', 'app-search', 'recursive component'),
        (html, '<h1>都市名検索</h1>', '@if (first) { <p>京</p> }', 'first', 'expected boolean'),
        (child, 'this.searched.emit(value)', 'this.searched.emit(123)', '123', 'emit expected string'),
        (child, 'this.draft = value;', 'this.value = value;', 'value = value', 'read-only binding'),
        (child, 'disabled: boolean = false', 'disabled: boolean', 'disabled:', 'requires a default'),
        (child, 'disabled: boolean = false', 'private disabled: boolean = false', 'disabled:', 'public component'),
        (child, 'searched: EventEmitter', 'click: EventEmitter', 'click:', 'conflicts with DOM'),
        (child, 'new EventEmitter<string>', 'new EventEmitter<int>', 'searched:', 'matching EventEmitter'),
        (child, 'onInit(): void', 'onInit(): int', 'onInit', 'synchronous lifecycle'),
        (entry, 'mount<SearchComponent>', 'mount', 'mount', 'mount<Component>'),
        (entry, 'mount<SearchComponent>', 'mount<Unknown>', 'mount', 'directly imported component'),
        (parent, 'scope: SearchScope,', '', 'service:', 'missing DI scope'),
        (parent, 'scope: SearchScope,', 'scope: SearchScope, scope: SearchScope,', 'scope:', 'duplicate scope'),
        (parent, 'scope: SearchScope,', 'scope: Unknown,', 'scope:', 'imported scope class'),
        (parent, 'scope: SearchScope,', 'providers: [],', 'providers:', 'unknown property'),
        (parent, 'scope: SearchScope,', 'template: "x",', 'template:', 'inline templates are disabled'),
    ]

    def reject(file, marker, reason, other=None):
        message = cli(sdk, work, 'check', fail=True)
        assert cli(sdk, work, 'build', fail=True) == message
        source = (other or file).read_text()
        prefix = source[:source.index(marker)].split('\n')
        expected = f'{other or file}\n{len(prefix)}\n{len(prefix[-1])+1}\n'
        assert expected in message and reason in message, (marker, expected, reason, message)
        assert js.read_bytes() == saved

    for file, old, new, marker, reason in cases:
        original = file.read_text()
        assert old in original
        file.write_text(original.replace(old, new, 1))
        reject(file, marker, reason)
        file.write_text(original)
    # Both placements in SearchComponent have a valid scope. A third path
    # through another parent must not borrow that scope from its siblings.
    start = entry.read_text()
    shell = folder / 'shell.html'
    (folder / 'shell.nx').write_text("""import { SearchComponent } from './search-component.nx';
import { SearchInputComponent } from './search-input-component.nx';
@Component({selector:"app-shell",templateUrl:"./shell.html"}) class Shell {}
""")
    entry.write_text("import { Shell } from './features/search/shell.nx';\n" +
                     start.replace('mount<SearchComponent>', 'mount<Shell>'))
    shell.write_text('<app-search/>')
    cli(sdk, work, 'check')
    shell.write_text('<app-search/><app-search-input value="outside"/>')
    reject(child, 'service:', 'missing DI scope')
    entry.write_text(start)
    cli(sdk, work, 'check')
    original = parent.read_text()
    parent.write_text(original.replace('searchFirst(value: string)', 'searchFirst(value: int)'))
    reject(parent, '$event', 'expected int, got string', html)
    sibling = folder / 'sibling.nx'
    sibling.write_text('@Component({selector:"app-search-input",templateUrl:"./empty.html"}) class Sibling {}')
    (folder / 'empty.html').write_text('<p></p>')
    parent.write_text("import { Sibling } from './sibling.nx';\n" + original)
    reject(parent, 'app-search-input', 'ambiguous component', html)
    parent.write_text(original)
    events = folder / 'search-events.nx'
    source = events.read_text()
    events.write_text("import { SearchService } from './search-service.nx';\n" +
                      source.replace('class SearchEvents {', 'class SearchEvents { constructor(private short: SearchService) {}'))
    reject(events, 'short', 'missing DI scope')
    # An import cycle is rejected by the loader before DI can be expanded.
    events.write_text("import { SearchComponent } from './search-component.nx';\n" +
                      source.replace('class SearchEvents {', 'class SearchEvents { constructor(private page: SearchComponent) {}'))
    failure = cli(sdk, work, 'check', fail=True)
    assert f'{events}\n1\n33\nimport cycle: {parent}' in failure, failure
    assert cli(sdk, work, 'build', fail=True) == failure
    events.write_text(source)
    cli(sdk, work, 'build')
    assert js.read_bytes() == saved
    original = html.read_text()
    html.write_text(original.replace('都市名検索', '都道府県検索'))
    cli(sdk, work, 'build')
    assert js.read_bytes() != saved
    html.write_text(original)
    if editor:
        overlay = work / 'overlay'
        for binary in ('naxus', 'naxus-editor'):
            for valid in (True, False, True):
                overlay.write_text(original if valid else original.replace('="first"', '="123"'))
                result = subprocess.run([sdk / 'bin' / binary, 'editor', parent, 'diagnostics', '0', html, overlay],
                                        cwd=work, capture_output=True, text=True, timeout=15)
                assert result.returncode == int(not valid), result
                assert ('expected string, got int' in result.stdout) == (not valid), result
    print(f'Components: {len(cases)} paired positions, output payload, selector collision, DI scope, cycle and recovery passed')
