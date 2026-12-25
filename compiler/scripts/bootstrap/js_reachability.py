"""Exercise JS reachability after semantic analysis with and without a mounted view."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory


def verify_reachability(sdk):
    examples = Path(__file__).resolve().parents[2] / 'examples'
    with TemporaryDirectory(prefix='naxus-live-') as tmp:
        app = Path(tmp) / 'store'
        ignore = shutil.ignore_patterns('out', '.naxus', '*.test.js')
        shutil.copytree(examples / 'store', app, ignore=ignore)
        shutil.copytree(examples / 'forms/features/profile', app / 'features/profile', ignore=ignore)
        entry = app / 'main.nx'

        def build(*flags, error=None):
            p = subprocess.run([sdk / 'bin/naxus-compiler', 'build', *flags], cwd=app,
                               text=True, capture_output=True, timeout=30)
            if error:
                assert p.returncode > 0 and error in p.stdout, p
                return
            assert p.returncode == 0, p
            mode = 'release' if '--release' in flags else 'debug'
            return (app / 'out' / mode / 'main.mjs').read_text(), p.stdout

        baseline = build('--release')[0]
        entry.write_text("import { ProfileComponent } from './features/profile/profile-component.nx';\n"
                         + entry.read_text())
        js, positions = build('--js-positions')
        assert js == baseline == build('--release')[0] == build()[0]
        assert 'function nxRepeat(' in js and 'function nxBranch(' in js
        assert 'function nxStore(' in js and 'function nxChannel(' in js
        assert 'function nxGroup(' not in js and 'function nxInput(' not in js
        assert 'function nxIndex(' in js and 'function nxValueCopy(' in js
        lines = positions.splitlines()
        traces = {lines[i+2] for i, s in enumerate(lines) if s == "trace"}
        assert "SearchState" in traces and "ProfileState" not in traces
        template = app / 'features/search/search-input.html'
        assert '.snapshot(' in js
        template.write_text(template.read_text().split('<button')[0])
        assert '.snapshot(' not in build()[0]
        # With no live Store even initial selector evaluation and tracing disappear.
        (app / 'root-component.nx').write_text("""@Component({ selector: "app-root", templateUrl: "./root.html" })
class RootComponent {
  label: string = "ready";
  unused: string = "DEAD_FIELD";
  onInit(): void { this.label = "initialized"; }
  change(): void { this.label = "clicked"; }
  hidden(s: string): string { return s.substring(0, s.length()); }
}
""")
        (app / 'root.html').write_text('<button (click)="change()">{{label}}</button>')
        entry.write_text("import { RootComponent } from './root-component.nx';\n"
                         + entry.read_text().replace('mount<SearchComponent>', 'mount<RootComponent>'))
        js, positions = build('--js-positions')
        assert 'initialized' in js and 'clicked' in js and 'DEAD_FIELD' not in js
        assert not any(name in js for name in ('nxStore', 'nxChannel', 'nxGroup', 'nxIndex',
                                               'nxValueCopy', 'scalarCount', 'nxInput('))
        assert 'trace' not in positions.splitlines()
        assert 'omit' in positions.splitlines()
        assert not any(name in js for name in ('nxBranch(', 'nxRepeat(', 'nxRegion(', 'nxBound(',
                                               'nxAttribute(', 'nxProperty(', 'nxChild('))
        unused = app / 'features/profile/profile-component.nx'
        unused.write_text(unused.read_text().rstrip()[:-1] + 'bad(): int { return "bad"; } }')
        build(error='expected int result')

        entry.write_text("""import { Browser } from '@naxus/browser/browser';
class App {
  constructor(private browser: Browser) {}
  unused(): void { this.browser.onClick("DEAD", this.hide); }
  hide(): void { console.log("dead"); }
  run() { console.log("control"); return 0.0; }
}
""")
        js, _ = build()
        assert 'control' in js and 'dead' not in js and 'nxOnClick' not in js
        entry.write_text(entry.read_text().replace('console.log("control")', 'this.unused()'))
        js, _ = build()
        assert 'dead' in js and 'nxOnClick' in js
