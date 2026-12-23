"""Keyed ranges in compiled external HTML, with real child Stores and outputs."""
import shutil

from component_browser import OBSERVE
from js_browser import PROFILES, cli
from store_browser import CHECK, EXAMPLE, TRACE


def verify(sdk, chrome, work, server, run):
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns('out', '.naxus'))
    entry = work / 'main.nx'
    entry.write_text(entry.read_text().replace('return 0.0;', 'this.ui.unmount("absent"); return 0.0;'))
    folder = work / 'features/search'
    (folder / 'search.html').write_text('''<h1>before</h1>
@for (city of results; track city.id) {
  <button (click)="showQuery(city.name)">{{city.name}}</button>
  <app-search-input [value]="city.name" (searched)="showQuery(city.name)"></app-search-input>
  @if (city.id > 1) { <p>{{city.id}}</p> } @else { <p>one</p> }
} @empty { <p>empty</p> }
<ul>@for (city of results; track city.name) {<li>{{city.name}}</li>}</ul>
<h1>after</h1>''')
    child = folder / 'search-input-component.nx'
    child.write_text(child.read_text().replace('  onInit()', '''  onDestroy(): void { console.log("destroy"); }
  onInit()'''))
    saved = None
    for profile, flags in PROFILES:
        cli(sdk, work, 'build', *flags)
        js = (work / 'out' / profile / 'main.mjs').read_bytes()
        assert saved is None or saved == js
        saved = js
        run(chrome, server, work, profile, 'keyed blocks', action=CHECK, observe=OBSERVE,
            before=TRACE, after=(folder / 'blocks.test.js').read_text())
