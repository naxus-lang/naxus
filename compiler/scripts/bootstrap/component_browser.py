"""Exercise generated components in the existing Chrome harness."""
from pathlib import Path
import shutil
from js_browser import PROFILES, cli

EXAMPLE = Path(__file__).resolve().parents[2] / 'examples/components'
# Instrument registrations, not just final DOM text. The production bundle
# has neither control exports nor test counters.
OBSERVE = """<script>
window.trace = [];
console.log = value => window.trace.push(String(value));
window.listeners = 0;
window.subscribers = 0;
window.channels = [];
const add = EventTarget.prototype.addEventListener;
const remove = EventTarget.prototype.removeEventListener;
const handlers = new Map();
EventTarget.prototype.addEventListener = function(type, fn, ...rest) {
  if (type === "input" || type === "click") {
    handlers.set(fn, [this, type]);
    window.listeners++;
  }
  return add.call(this, type, fn, ...rest);
};
EventTarget.prototype.removeEventListener = function(type, fn, ...rest) {
  const saved = handlers.get(fn);
  if (saved && saved[0] === this && saved[1] === type) {
    handlers.delete(fn);
    window.listeners--;
  }
  return remove.call(this, type, fn, ...rest);
};
</script>"""
TRACE = """
const makeChannel = nxChannel;
nxChannel = function() {
  const source = makeChannel();
  window.channels.push(source);
  const subscribe = source.subscribe;
  source.subscribe = (owner, fn) => {
    subscribe(owner, fn);
    const off = owner.off.pop();
    window.subscribers++;
    owner.off.push(() => { off(); window.subscribers--; });
  };
  return source;
};
"""
SMOKE = """
const inputs = document.querySelectorAll("input");
if (inputs.length !== 2 || inputs[1].value !== "大阪") throw Error("initial inputs");
inputs[0].value = "京";
inputs[0].dispatchEvent(new Event("input"));
document.querySelectorAll("button")[1].click();
if (JSON.stringify(window.trace) !== JSON.stringify(["京","1","大阪","1"]))
  throw Error(JSON.stringify(window.trace));
"""


def verify(sdk, chrome, work, server, run):
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns("out", ".naxus"))
    page = work / 'index.html'
    cli(sdk, work, 'build')
    run(chrome, server, work, 'debug', 'component search', action=SMOKE, observe=OBSERVE)

    folder = work / 'features/search'
    page.write_text(page.read_text().replace('</main>',
        '</main><main id="other"></main><input id="observer"><button id="outside"></button>'))
    entry = work / 'main.nx'
    entry.write_text(entry.read_text().replace('return 0.0;', '''
    this.ui.mount<SearchComponent>("other");
    this.ui.unmount("absent");
    return 0.0;'''))
    parent = folder / 'search-component.nx'
    parent.write_text(parent.read_text().replace('  searchFirst(', '''
  onInit(): void { console.log("parent"); }
  onDestroy(): void { console.log("parent destroyed"); }
  searchFirst('''))
    child = folder / 'search-input-component.nx'
    browser = "import { Browser } from '@naxus/browser/browser';\n"
    service = folder / 'search-service.nx'
    service.write_text(browser + service.read_text().replace('  search(value:', '''
  constructor(private browser: Browser) {}
  watch(): void { this.browser.onInput("observer", this.show); }
  show(): void { console.log(this.count); }
  search(value:'''))
    child.write_text(browser + child.read_text()
                     .replace('constructor(', 'constructor(private browser: Browser, ')
                     .replace('this.draft = this.value;', 'console.log("change"); console.log(this.value); this.draft = this.value;')
                     .replace('this.events.updated()', '''console.log("init");
    this.browser.onClick("outside", this.show);
    this.browser.onClick("outside", this.show);
    this.service.watch();
    this.events.updated()''')
                     .replace('  report()', '  show(): void { console.log(this.draft); }\n  report()')
                     .replace('this.received =', 'console.log("tick"); this.received =')
                     .replace('this.draft = value;', 'console.log("input"); this.draft = value;')
                     .replace('  report()', '  onDestroy(): void { console.log("destroy"); console.log(this.draft); }\n  report()'))
    # Expressions are lowered from checked operands. Include a comparison,
    # multiple parameters, a DOM event property, literal text and an attribute.
    page_html = folder / 'search.html'
    page_html.write_text(page_html.read_text().replace('<h1>都市名検索</h1>',
        '<h1 [attr.data-city]="second">検索 {{ second }}</h1>'
        '<button type="button" (click)="probe(first == \'\', $event.type)">test</button>'))
    parent.write_text(parent.read_text().replace('  searchFirst(', """
  probe(empty: boolean, name: string): void { if (empty) { console.log("true"); } console.log(name); }
  searchFirst("""))
    saved = None
    for profile, flags in PROFILES:
        cli(sdk, work, 'build', *flags)
        path = work / 'out' / profile / 'main.mjs'
        js = path.read_text()
        assert saved is None or saved == js
        saved = js
        assert 'lifetime.test' not in js and 'window.channels' not in js
        assert list(path.parent.rglob('*.mjs')) == [path]
        run(chrome, server, work, profile, 'component lifecycle',
            action='if (!window.finished) throw Error("incomplete lifecycle");',
            observe=OBSERVE, before=TRACE, after=(folder / 'lifetime.test.js').read_text())
