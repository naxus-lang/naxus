"""Check service-to-native calls with the installed SDK, without opening a socket."""
import os
from pathlib import Path
from shutil import copytree
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'scripts/bootstrap/fixtures/pg-boundary/http-methods'


def verify(sdk, work):
    src = copytree(ROOT/'examples/web', work/'app')
    copytree(FIXTURES, src, dirs_exist_ok=True)
    (src/'naxus.toml').write_text('name="web"\nversion="1"\ntype="application"\n')
    cli = sdk/'bin/naxus'
    controller = src/'api-controller.nx'
    store = src/'request-store.nx'
    # Still load and check the class, but remove the only call that needs
    # PostgreSQL. This SDK test must also work without an installed libpq.
    controller.write_text(controller.read_text().replace('this.store.save(input)', 'this.store.identity(input)'))
    env = dict(os.environ, NAXUS_SDK=str(sdk), NAXUS_BOOTSTRAP_TRACE='1')

    def run(*args, error=None):
        result = subprocess.run([cli, *args], cwd=src, env=env, text=True, capture_output=True, timeout=60)
        if error is None:
            assert result.returncode == 0, result
        else:
            assert result.returncode == 1 and error in result.stdout + result.stderr, result
        return result

    for profile, flags in [('debug', ()), ('release', ('--release',))]:
        for i in range(2):
            built = run('build', '--explain-cache', *flags)
            links = [row.split('\t') for row in built.stderr.splitlines() if row.startswith('link\t')]
            assert len(links) == 1 and '-lpq' not in links[0], built
            if i:
                assert 'IR cache hit' in built.stdout, built
        binary = src/'out'/profile/'web'
        assert '/libpq.' not in subprocess.check_output(['otool', '-L', binary], text=True)
    run('compile', 'main.nx', '-o', 'verified.ll')
    ir = (src/'verified.ll').read_text()
    assert '@rx.send(' in ir and ir.count('declare void @nx_app_abort(ptr)') == 1
    assert 'call i64 @nx_app_cookie(' in ir and '@RequestCookie.marker' not in ir
    assert '@PQ' not in ir and '@RequestStore.save' not in ir
    assert ir.count('define internal ptr @RequestStore.identity$.string(') == 1
    assert ir.count('call ptr @RequestStore.identity$.string(') == 2
    assert 'call i64 @strlen(' in ir and 'call i32 @strcmp(' in ir
    print('shared methods, unused libpq exclusion and IR reuse in both profiles OK')
    run('compile', 'main.nx', '--no-extern', '-o', 'bad.ll', error='extern disabled')
    assert not (src/'bad.ll').exists()
    binary = src/'out/debug/web'
    good = binary.read_bytes()
    cases = [
        (controller, 'strlen("hi")', 'strlen(4)', 'C argument type mismatch'),
        (controller, 'strlen("hi")', 'strlen()', 'C function arity mismatch'),
        (controller, 'strlen("hi")', 'unknown("hi")', 'unsupported provider statement'),
        (controller, 'this.store.valid(true,', 'this.store.valid(1,', 'unsupported provider statement'),
        (controller, 'this.store.identity(req.body)', 'this.store.identity(req)', 'unsupported provider statement'),
        (store, 'CInt(i64(2147483648))', 'CInt("bad")', 'expected integer'),
        (store, 'return value * 2;', 'return missing;', 'missing'),
    ]
    for file, before, after, message in cases:
        original = file.read_text()
        assert original.count(before) == 1
        file.write_text(original.replace(before, after))
        run('compile', 'main.nx', '-o', 'bad.ll', error=message)
        assert not (src/'bad.ll').exists()
        rejected = run('build', error=message)
        if after == 'unknown("hi")':
            line = next(i for i, row in enumerate(original.splitlines(), 1) if before in row)
            column = original.splitlines()[line - 1].index('size') + 1
            assert f'api-controller.nx\n{line}\n{column}\n{message} size' in rejected.stdout, rejected
        assert binary.read_bytes() == good
        file.write_text(original)
    run('build')
    print(len(cases), 'invalid callers and callees rejected before IR, prior binary intact, rebuild OK')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions must be enabled')
    with TemporaryDirectory() as tmp:
        verify(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
