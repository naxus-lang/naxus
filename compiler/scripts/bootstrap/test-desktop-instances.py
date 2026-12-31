"""Check both registered targets against the same #139 trace and SDK."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
COMMON = runpy.run_path(str(HERE / 'test-component-instances.py'))
STEPS = COMMON['STEPS']
FIXTURE = COMMON['FIXTURE']
cli = COMMON['cli']
WEB = """import { Board } from './board.nx';
import { WebApplication } from '@naxus/app';
import { WebServer } from '@naxus/web';

@WebApplication({ root: Board })
class App {
  constructor(private server: WebServer) {}
  run() { return this.server.listen(8080); }
}
"""
DESKTOP = """import { Board } from './board.nx';
import { DesktopApplication } from '@naxus/app';
import { DesktopHost } from '@naxus/desktop/desktop-host';

@DesktopApplication({ root: Board })
class App {
  constructor(private desktop: DesktopHost) {}
  run() { return this.desktop.open(); }
}
"""


def fixture(app, desktop):
    src = app if desktop else app / 'src'
    shutil.copytree(FIXTURE, src, ignore=shutil.ignore_patterns('out', '.naxus', 'naxus.toml'))
    (app / 'naxus.toml').write_text('name="component-instances"\nversion="0.1.0"\n')
    (src / 'main.nx').write_text(DESKTOP if desktop else WEB)
    if not desktop:
        (app / 'index.html').write_text('<!doctype html><meta charset=utf-8><app-board id="app"></app-board>')
    return src


def desktop_client(app, url):
    path = app / 'search.nx'
    source = path.read_text()
    old = 'this.ticket = this.http.request("POST", "/test/search", this.query, this.loaded);'
    assert source.count(old) == 1
    source = source.replace('@naxus/browser/http-client', '@naxus/desktop/http-client')
    source = source.replace(old, f'''let url = "{url}";
    if (this.query == "待機") {{ url = url + "?hold"; }}
    this.ticket = this.http.request("POST", url, this.query);
    if (this.ticket > 0) {{
      this.http.completed(this.ticket).subscribe(this, t => this.loaded(t));
    }}''')
    source = source.replace('  loaded(): void {', '  loaded(t: int): void {')
    source = source.replace('let body = this.http.body(this.ticket);', '''let body = this.http.body(t);
    if (this.http.status(t) != 200) { console.log("unexpected HTTP status"); }''')
    path.write_text(source)


def build_probe(sdk, app, root, profile):
    module = root / 'desktop.ll'
    probe = root / 'probe'
    debug = profile == 'debug'
    subprocess.run([sdk / 'bin/naxus-compiler', 'compile', 'main.nx', '-o', module],
                   cwd=app, timeout=45, check=True)
    ir = module.read_text()
    # A two-argument output has a local slot after each parameter.
    # LLVM opaque pointers accept a mismatched call until it is executed.
    result = re.findall(r'call void @Search\.choose\$\.string\.string\(([^)]+)\)', ir)
    assert result == ['ptr %c, ptr %first, ptr %second, ptr %failed'], result
    assert ir.count('call ptr @ui_watch(') == 2
    assert 'HttpClient' not in ir, 'trial declarations must not provide a fallback'
    for hook in ('ptr @ui_completed', 'i32 @ui_request', 'void @ui_abort_request',
                 'i32 @ui_status', 'ptr @ui_body', 'ptr @ui_own'):
        assert ir.count('call ' + hook + '(') == 1, hook
    assert len(re.findall(r'define internal void @render\d+\(', ir)) == 3
    libs = [sdk / 'lib' / ('libnaxus_' + name + ('_debug' if debug else '') + '.a')
            for name in ('desktop', 'tasks')]
    subprocess.run(['/usr/bin/clang', '-fobjc-arc', '-fmodules', '-Wall', '-Wextra', '-Werror',
                    '-Wno-override-module', '-O0' if debug else '-O2', f'-fmodules-cache-path={root}/modules',
                    '-I', sdk / 'runtime', HERE / 'desktop-instances.m', module, *libs, '-o', probe],
                   cwd=root, timeout=60, check=True)
    return probe


def trace(steps):
    # Supply actions only. The probe reads the live window, never the oracle.
    for step in steps:
        side, _, op = step['action'].rpartition('.')
        yield dict(side=side, op=op, title=COMMON['LABELS'].get(op, ''),
                   **{k: step[k] for k in ('value', 'row', 'selection', 'hold', 'reply') if k in step})


def check(log, steps):
    expected, events, count = {}, [], 0
    for line in log.splitlines():
        if line == 'closed':
            assert count == len(steps), count
            return
        if not line.startswith('sample '):
            events.append(int(line) if line.isdecimal() else line)
            continue
        _, index, state = line.split(' ', 2)
        assert int(index) == count
        step = steps[count]
        count += 1
        for side in ('L', 'R'):
            if side in step:
                if step[side] is None:
                    del expected[side]
                else:
                    expected[side] = step[side]
        actual = json.loads(state)
        print(step['action'], events, actual, flush=True)
        assert events == step['events'], (step['action'], events, step['events'])
        assert actual == [[k, expected[k]] for k in sorted(expected)], (step['action'], actual, expected)
        events.clear()
    raise AssertionError('missing close')


def native(probe, folder, steps, stage):
    actions = folder / 'steps.json'
    actions.write_text(json.dumps(list(trace(steps)), ensure_ascii=False))
    run = subprocess.run([probe], cwd=folder, timeout=30, capture_output=True, text=True,
                         env=dict(os.environ, NX_UI_PAINT_STAGE=stage, NX_STEPS=str(actions)))
    log = 'desktop.log' if stage == '4' else 'standard.log'
    (folder / log).write_text(run.stdout + run.stderr)
    assert run.returncode == 0, (run.returncode, run.stdout, run.stderr)
    check(run.stdout, steps)


def cancel_in_flight(probe, root):
    # Additional transport check, excluded from the common 86 operations.
    actions = root / 'abort.json'
    steps = list(trace(STEPS['setup'] + STEPS['http']))
    steps[1]['value'] = '待機'
    actions.write_text(json.dumps(steps, ensure_ascii=False))
    run = subprocess.run([probe], cwd=root, timeout=12, capture_output=True, text=True,
                         env=dict(os.environ, NX_UI_PAINT_STAGE='4', NX_ABORT_TEST='1', NX_STEPS=str(actions)))
    (root / 'abort.log').write_text(run.stdout + run.stderr)
    assert run.returncode == 0 and 'cancelled in flight' in run.stdout, (run.returncode, run.stdout, run.stderr)
    assert 'doneL' not in run.stdout and 'doneR' not in run.stdout
    print('Desktop cancellation after POST, before response passed', flush=True)


def cases():
    for name, groups in STEPS['cases'].items():
        yield name, [step for group in groups for step in STEPS[group]]


def web(sdk, root, profile, flags):
    app = root / 'web'
    fixture(app, False)
    cli(sdk, app, 'check')
    cli(sdk, app, 'build', *flags)
    js = (app / 'out' / profile / 'main.mjs').read_bytes()
    assert js and (app / 'out' / profile / 'component-instances').is_file()
    print(profile, 'Web built', hashlib.sha256(js).hexdigest(), flush=True)
    return js


def identity(sdk, root):
    # Compile each alternative as real Naxus. Only the targeted assertion
    # failure counts as detection. A broken compile or trap must fail here.
    core = HERE.parents[1] / 'desktop-core'
    for case, old, new in (
        ('control', '', ''),
        ('definition', 'row.site == site', 'row.definition == definition'),
        ('parent', 'row.parent == parent', 'true'),
        ('key', 'row.key == key', 'true'),
    ):
        app = root / ('identity-' + case)
        (app / 'src').mkdir(parents=True)
        shutil.copyfile(core / 'naxus.toml.in', app / 'naxus.toml')
        for name in ('instance.nx', 'instances.nx', 'instances.test.nx'):
            source = (core / 'src' / name).read_text()
            if name == 'instances.nx' and old:
                assert source.count(old) == 1
                source = source.replace(old, new)
            (app / 'src' / name).write_text(source)
        result = subprocess.run([sdk / 'bin/naxus', 'test', 'identity', '--junit'],
                                cwd=app, capture_output=True, text=True, timeout=30)
        assert result.returncode == int(bool(old)), result
        report = ET.fromstring(result.stdout)
        assert report.get('tests') == '1' and not report.findall('testcase/skipped'), result
        assert len(report.findall('testcase/failure')) == int(bool(old)), result
        print('Compiled identity', case, 'detected' if old else 'passed', flush=True)


def run(sdk, root, target):
    vectors = list(cases())
    assert len(vectors) == 9 and sum(len(steps) for _, steps in vectors) == 86
    for profile, flags in COMMON['PROFILES']:
        folder = root / profile
        folder.mkdir(parents=True)
        if target != 'desktop':
            js = web(sdk, folder, profile, flags)
        with COMMON['server'](sdk, folder, profile, flags, registered=True) as url:
            if target != 'web':
                app = folder / 'desktop'
                fixture(app, True)
                desktop_client(app, url.removesuffix('page') + 'search')
                cli(sdk, app, 'check')
                cli(sdk, app, 'build', *flags)
                assert (app / 'out' / profile / 'component-instances').is_file()
                probe = build_probe(sdk, app, folder, profile)
                print(profile, 'Desktop built', flush=True)
            for case, steps in vectors:
                path = folder / case
                path.mkdir()
                if target != 'web':
                    for stage in ('0', '4'):
                        native(probe, path, steps, stage)
                        print(profile, 'Desktop', stage, case, len(steps), 'passed', flush=True)
                if target != 'desktop':
                    COMMON['scenario'](path / 'browser', url, js, steps)
                    print(profile, 'Web', case, len(steps), 'passed', flush=True)
            if target != 'web':
                cancel_in_flight(probe, folder)
        print(profile, target, '9 cases, 86 steps passed', flush=True)
    if target != 'web':
        identity(sdk, root)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('enable assertions')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    parser.add_argument('--target', choices=['both', 'web', 'desktop'], default='both')
    parser.add_argument('--keep', type=Path)
    args = parser.parse_args()
    sdk = args.sdk.resolve()
    subprocess.run(['shasum', '-a', '256', '-c', '--quiet', 'SHA256SUMS'], cwd=sdk, check=True)
    for item in (sdk / 'SHA256SUMS', FIXTURE / 'steps.json'):
        print(item, hashlib.sha256(item.read_bytes()).hexdigest(), flush=True)
    with TemporaryDirectory() as tmp:
        # The HTTP interface is a design under review. Supply its source
        # declaration to both targets in one private development SDK. No
        # changes to the input SDK or to the compiler, libraries or runtime.
        trial = Path(tmp) / 'sdk'
        shutil.copytree(sdk, trial)
        path = trial / 'packages/@naxus/desktop/http-client.nx'
        assert not path.exists(), 'review declaration has become a public package'
        shutil.copyfile(HERE / 'fixtures/desktop-review/http-client.nx', path)
        runpy.run_path(str(HERE / 'test-sdk.py'))['checksums'](trial)
        subprocess.run(['shasum', '-a', '256', '-c', '--quiet', 'SHA256SUMS'], cwd=trial, check=True)
        items = (trial / 'SHA256SUMS').read_text().splitlines()
        assert sorted(items) == sorted((sdk / 'SHA256SUMS').read_text().splitlines() + [
            hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + str(path.relative_to(trial))])
        print('Trial SDK', len(items), hashlib.sha256((trial / 'SHA256SUMS').read_bytes()).hexdigest(), flush=True)
        os.environ['NAXUS_SDK'] = str(trial)
        run(trial, args.keep.resolve() if args.keep else Path(tmp), args.target)
