"""Measure the M26 site in isolation and as a whole. Keep raw samples outside the tree."""
import argparse
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import runpy
import shutil
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter_ns

from js_browser import cli

ROUTING = runpy.run_path(str(Path(__file__).with_name('test-routing.py')))
SITE = ROUTING['EXAMPLES'] / 'site'
FIXTURE = Path(__file__).parent / 'fixtures/site'
WARMUP = 5
SIZES = (100, 1000, 10000)
CONTROLS = {'search': ['search', 'mount'], 'examples': ['example', 'mount'],
            'appearance': ['theme', 'mount'], 'site': ['search', 'example', 'theme', 'mount', 'visit']}


def prepare(sdk, root, files):
    for name in [*CONTROLS, *SIZES]:
        app = shutil.copytree(SITE, root / str(name), ignore=ROUTING['IGNORE'])
        page = (app / 'index.html').read_text().replace('/out/debug/main.mjs', f'/{name}.mjs')
        prefix = ''
        suffix = (FIXTURE / 'measure.js').read_text()
        if name in SIZES:
            # Lists are available to mounted JS applications. Invoke only the
            # checked search workload for this sample, without constructing DOM.
            n, rounds = name, 100000 // name
            shutil.copyfile(FIXTURE / 'query-batch.nx', app / 'query-batch.nx')
            main = app / 'main.nx'
            entry = main.read_text()
            import_batch = "import { QueryBatch } from './query-batch.nx';\n"
            run = f'this.batch.run({n}, {rounds});'
            manifest = app / 'naxus.toml'
            original = manifest.read_text()
            manifest.write_text(original.replace('"js"', '"native"'))
            main.write_text(import_batch + 'class App { constructor(private batch: QueryBatch) {} run() {'
                            + run + 'return 0.0;} }')
            cli(sdk, app, 'build', '--release')
            shutil.copy2(app / 'out/release/site', root / f'native-{n}')
            manifest.write_text(original)
            main.write_text(import_batch + entry.replace('constructor(', 'constructor(private batch: QueryBatch, ')
                            .replace('this.ui.mount', run + ' this.ui.mount'))
            prefix = '''
let start;
console.log = value => {
  if (value === "begin") start = performance.now();
  else window.result = [performance.now() - start, String(value)];
};
nxMount = () => {};
'''
            suffix = 'window.batch = main;'
        elif name != 'site':
            # Same shell, navigation and routes. Drop unused imports along with tags.
            for feature in ('search', 'examples', 'appearance'):
                if feature == name:
                    continue
                if feature == 'appearance':
                    component = app / 'app/app-component.nx'
                    component.write_text('\n'.join(line for line in component.read_text().split('class AppComponent')[0]
                                                   .splitlines() if 'Appearance' not in line and 'Store' not in line)
                                         + '\nclass AppComponent {}\n')
                    html = app / 'app/app.html'
                    html.write_text(html.read_text().replace('[attr.data-theme]="theme"', 'data-theme="dark"'))
                else:
                    component = app / 'features/home/home-component.nx'
                    component.write_text('\n'.join(line for line in component.read_text().splitlines()
                                                   if f'../{feature}/' not in line) + '\n')
                    html = app / 'features/home/home.html'
                html.write_text(html.read_text().replace(f'<app-{feature}></app-{feature}>', ''))
        cli(sdk, app, 'build', '--release')
        body = (app / 'out/release/main.mjs').read_bytes()
        files[f'/?{name}'] = ('text/html', page.encode())
        files[f'/{name}.mjs'] = ('text/javascript', prefix.encode() + body + suffix.encode())
        yield str(name), len(body)


def measure(root, chrome, url, runs):
    report = {}
    with ROUTING['tab'](chrome, root / 'profile', url, commands=True) as (evaluate, send):
        def frame(name):
            return lambda expr: evaluate(f'window.frames["f{name}"].eval({json.dumps(expr)})')
        for name in [*CONTROLS, *SIZES]:
            ev = frame(name)
            ROUTING['until'](lambda: evaluate(f'!!window.frames["f{name}"]'))
            ROUTING['until'](lambda: ev('!!window.batch' if name in SIZES else '!!window.sample'))
        report['browser'] = send('Browser.getVersion')['result']['product']
        samples = {}
        for iteration in range(-WARMUP, runs):
            for size in SIZES:
                rounds = 100000 // size
                expected = str(9007199254740993 + rounds * (size // 10 + size - 9))
                ev = frame(size)
                for target in (['native', 'js'] if iteration % 2 else ['js', 'native']):
                    if target == 'native':
                        start = perf_counter_ns()
                        p = subprocess.run([root / f'native-{size}'], check=True, capture_output=True, timeout=15)
                        ms = (perf_counter_ns() - start) / 1e6
                        assert p.stdout.splitlines() == [b'begin', expected.encode()] and not p.stderr, p
                    else:
                        ms, total = ev('batch();result')
                        assert total == expected, total
                    if iteration >= 0:
                        samples.setdefault(f'{target}-{size}', []).append(ms * 1000 / rounds)
            for name in (list(CONTROLS) if iteration % 2 else reversed(CONTROLS)):
                ev = frame(name)
                for kind in CONTROLS[name]:
                    count = {'mount': 50, 'visit': 1}.get(kind, 200)
                    ev(f'sample("{kind}", {count});void 0')
                    us = ROUTING['until'](lambda: (ev('result'),) if ev('result!=null') else None)[0]
                    assert isinstance(us, (int, float)), us
                    if iteration >= 0:
                        samples.setdefault(name + '-' + kind, []).append(us)
        # Take heap measurements separately. No forced collection in timed loops.
        evaluate('document.querySelectorAll(\'iframe:not([name="fsite"])\').forEach(f=>f.remove())')
        ev = frame("site")
        memory = []
        for remounts in (10, 100, 100):
            ev(f'sample("mount",{remounts});void 0')
            ROUTING['until'](lambda: ev('typeof result==="number"'))
            # Flush layout and collect after two frames, including the warmup.
            ev('window.ready=false;requestAnimationFrame(()=>requestAnimationFrame(()=>window.ready=true))')
            ROUTING['until'](lambda: ev('ready'))
            send('HeapProfiler.collectGarbage')
            memory.append(dict(send('Memory.getDOMCounters')['result'],
                               used=send('Runtime.getHeapUsage')['result']['usedSize']))
        report.update(us=samples, medians={k: median(v) for k, v in samples.items()}, memory=memory)
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('sdk', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--runs', default=21, type=int)
    parser.add_argument('--chrome', default=os.environ.get('CHROME') or shutil.which('chromium')
                        or shutil.which('google-chrome') or '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    args = parser.parse_args()
    with TemporaryDirectory() as folder, ThreadingHTTPServer(('127.0.0.1', 0), ROUTING['Fixture']) as server:
        root = Path(folder).resolve()
        server.files = {}
        sizes = dict(prepare(args.sdk.resolve(), root, server.files))
        page = ''.join(f'<iframe name="f{name}" src="/?{name}"></iframe>' for name in [*CONTROLS, *SIZES])
        server.files['/'] = ('text/html', page.encode())
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = measure(root, args.chrome, f'http://127.0.0.1:{server.server_port}/', args.runs)
            result.update(platform=platform.platform(), bytes=sizes, warmups=WARMUP, runs=args.runs)
            args.output.write_text(json.dumps(result, indent=2))
            print(sizes, result['medians'], result['memory'])
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    main()
