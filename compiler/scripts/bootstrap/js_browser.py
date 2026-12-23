"""Browser SDK checks that need no browser, including the portable search fixture."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

EXAMPLE = Path(__file__).resolve().parents[2] / 'examples/browser'
CASES = [('', 70), ('札幌', 0), ('京', 30), ('東京', 10), ('<b>大阪</b>', 0)]
PROFILES = [('debug', []), ('release', ['--release'])]


def cli(sdk, work, *args, fail=False):
    result = subprocess.run([sdk / 'bin/naxus', *args], cwd=work, timeout=30,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert result.returncode == int(fail), (args, result.returncode, result.stdout)
    return result.stdout


def sample(work):
    work.mkdir()
    for file in ('main.nx', 'search.nx', 'naxus.toml', 'index.html'):
        shutil.copyfile(EXAMPLE / file, work / file)


def portable(sdk, work):
    work.mkdir()
    shutil.copyfile(EXAMPLE / 'search.nx', work / 'search.nx')
    calls = ''.join(f'console.log(this.search.sum("{query}"));\n' for query, _ in CASES)
    (work / 'main.nx').write_text('import { Search } from "./search.nx";\n'
                                  'class App { constructor(private search: Search) {} run(){\n'
                                  + calls + 'return 0.0;} }')
    expected = ''.join(f'{total}\n' for _, total in CASES).encode()
    for target in ('native', 'js'):
        (work / 'naxus.toml').write_text('name="search"\nversion="1"\ntype="application"\n'
                                         f'target="{target}"\nentry="main.nx"\n')
        cli(sdk, work, 'check')
        for profile, flags in PROFILES:
            cli(sdk, work, 'build', *flags)
            out = work / 'out' / profile
            command = [out / 'search']
            if target == 'js':
                program = out / 'main.mjs'
                assert 'document' not in program.read_text()
                command = ['node', program]
            run = subprocess.run(command, check=True, capture_output=True, timeout=10)
            assert (run.stdout, run.stderr) == (expected, b''), (target, profile, run)


def bindings(sdk, work):
    sample(work)
    entry = work / 'main.nx'
    config = work / 'naxus.toml'
    source = entry.read_text()
    manifest = config.read_text()

    def build():
        cli(sdk, work, 'check')
        for profile, flags in PROFILES:
            cli(sdk, work, 'build', *flags)
            out = work / 'out' / profile
            assert list(out.rglob('*.mjs')) == [out / 'main.mjs']
            text = (out / 'main.mjs').read_text()
            assert text.count('function nxSetText(') == 1 and 'import(' not in text

    def snapshot():
        return {p: p.read_bytes() for p in (work / 'out').rglob('*') if p.is_file()}

    build()
    good = snapshot()

    def reject(code, reason, location):
        entry.write_text(code)
        message = cli(sdk, work, 'check', fail=True)
        assert reason in message and str(entry) + '\n' + location in message, message
        for _, flags in PROFILES:
            assert cli(sdk, work, 'build', *flags, fail=True) == message
        assert snapshot() == good

    config.write_text(manifest.replace('"js"', '"native"'))
    reject(source, 'NX2604 @naxus/browser does not support target native', '1\n25\n')
    config.write_text(manifest)
    for code in [source.replace('clear(): void', 'clear(n: int): void'),
                 source.replace('clear(): void', 'clear(): int').replace('this.render();', 'this.render(); return 1;', 1),
                 source.replace('this.clear);', 'this.unknown);'),
                 source.replace('this.clear);', 'this.clear());')]:
        reject(code, 'expected this.method with signature (): void', '21\n40\n')
    reject(source.replace('this.browser.setValue', 'let s="x";console.log(s+s);this.browser.setValue'),
           'App.run -> App.clear requires heap', '19\n3\n')
    reject(source.replace('@Requires("runtime")', '@Requires()'),
           'App.run -> App.render requires runtime', '19\n3\n')
    reject(source.replace('this.browser.onClick("clear", this.clear)', 'this.browser.onClick("clear")'),
           'invalid argument count for onClick', '21\n18\n')
    entry.write_text(source)
    build()
    assert snapshot() == good
    cli(sdk, work, 'clean')
    build()
    assert snapshot() == good
    entry.write_text(source.split('  render()')[0] +
                     '  run(){this.browser.setInt("total",9007199254740993);return 0.0;} }')
    cli(sdk, work, 'build')
    text = (work / 'out/debug/main.mjs').read_text()
    assert 'function nxSetText(' in text and 'nxInputValue' not in text and 'addEventListener' not in text
    # An application cannot declare its own runtime symbols.
    (work / 'search.nx').write_text('class Search { @JsRuntime(nxSetValue) set(): void {} }')
    entry.write_text(source.split('  render()')[0] + '  run(){this.search.set();return 0.0;} }')
    assert 'unsupported decorated object method' in cli(sdk, work, 'check', fail=True)


def verify_browser_bindings(sdk):
    with TemporaryDirectory(prefix='naxus-browser-bindings-') as folder:
        root = Path(folder).resolve()
        portable(sdk, root / 'portable')
        bindings(sdk, root / 'bindings')
    print('Browser bindings, delayed dependencies, output protection and portable search passed')
