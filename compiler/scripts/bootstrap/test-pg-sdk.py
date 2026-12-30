"""Check the installed PostgreSQL modules and link boundaries on macOS."""
import argparse
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from file_metadata import check_boundaries, check_cache, check_files, check_source
from migration_history import check_history

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = 'naxus-migrate'
IMPORTS = """import { PgSync } from '@naxus/orm/pg-sync';
import { PgAsync } from '@naxus/orm/async/pg-async';
import { PgMigration } from '@naxus/migration/pg-migration';
import { PQconnectdb } from '@naxus/orm/pg-ffi';
"""
SNAPSHOT = """import { PgProjection } from '@naxus/orm/pg-projection';
import { Snapshot } from './snapshot.nx';
"""
LIVE = """class App {
  run() {
    let view = new PgProjection { firstColumn: 0, width: 2, firstCell: 0, rows: 7 };
    let saved = new Snapshot { view: view };
    console.log(saved.view.rows);
    return 0.0;
  }
}
"""
PLAIN = 'class App { run() { console.log("ok"); return 0.0; } }'
DEAD = """class App {
  unused(): void { let db = PQconnectdb("never reached"); }
  run() {
    if (false) { let db = PQconnectdb("never reached"); }
    console.log("ok");
    return 0.0;
  }
}"""


def installed(sdk):
    # Migration copies private sources into a fresh directory at invocation.
    source = ROOT.parent / 'cli/migrate'
    target = sdk / 'lib/migrate'
    sources = {p.name: p for p in source.glob('*.nx')}
    assert {str(f.relative_to(target)) for f in target.rglob('*') if f.is_file()} == set(sources)
    for name, src in sources.items():
        assert (target / name).read_bytes() == src.read_bytes(), name
    launcher = sdk / 'bin' / LAUNCHER
    assert os.access(launcher, os.X_OK) and launcher.read_bytes() == (source / LAUNCHER).read_bytes()
    subprocess.run(['/bin/sh', '-n', launcher], check=True)
    for module in ('schema', 'orm', 'migration', 'io'):
        folder = ROOT / 'packages/@naxus' / module
        for file in folder.rglob('*'):
            if file.suffix in ('.nx', '.toml', '.c'):
                assert (sdk / file.relative_to(ROOT)).read_bytes() == file.read_bytes(), file
    for binary in (sdk / 'bin').iterdir():
        with binary.open('rb') as stream:
            script = stream.read(2) == b'#!'
        if not script:
            assert '/libpq.' not in subprocess.check_output(['otool', '-L', binary], text=True), binary
    print('Installed modules, Migration sources and SDK tools without libpq OK')


def verify(sdk, work, with_pq):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('NAXUS_', 'PG'))}
    env['NAXUS_BOOTSTRAP_TRACE'] = '1'
    env['PGSERVICEFILE'] = str(work / 'no-services')
    cli = sdk / 'bin/naxus'

    def run(*args, cwd=work, code=0):
        p = subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, timeout=90)
        assert p.returncode == code, p
        return p

    def links(result, count):
        plans = [s.split('\t') for s in result.stderr.splitlines() if s.startswith('link\t')]
        assert len(plans) == 1 and plans[0].count('-lpq') == count, result
        assert not any(arg.endswith(('/naxus_service_pg.c', '/pool.c')) for arg in plans[0])
        if not count:
            assert not any('/libpq/' in arg for arg in plans[0])

    def build(label, entry, count=0):
        out = work / mode / label
        out.parent.mkdir(exist_ok=True)
        result = run(sdk / 'bin/naxus-compiler', 'build', entry, sdk, out, *flags)
        links(result, count)
        exe = out / 'naxus'
        ir = (out / 'main.ll').read_text()
        symbols = run('nm', '-u', exe).stdout
        all_symbols = run('nm', exe).stdout
        assert 'nx_bootstrap_' not in ir and '_nx_bootstrap_' not in all_symbols, label
        assert 'naxus_bootstrap' not in result.stderr, result
        both = label in ('history', 'migration', 'metadata')
        assert ('libnaxus_sha256' in result.stderr) == (both or label == 'text-only'), label
        assert ('_nx_path_kind' in all_symbols) == (both or label == 'kind-only'), label
        assert ('_nx_sha256_' in all_symbols) == (both or label == 'text-only'), label
        if both:
            for symbol in ('nx_path_kind', 'nx_sha256_file', 'nx_sha256_text'):
                assert f'@{symbol}(' in ir and f'_{symbol}' in all_symbols, label
        assert run('otool', '-L', exe).stdout.count('/libpq.') == count
        assert ('@PQconnectdb(' in ir) == bool(count)
        assert ('_PQconnectdb' in symbols) == bool(count)
        if not count:
            assert '@PQ' not in ir and '_PQ' not in symbols and 'never reached' not in ir
        assert all(x not in ir for x in ('@nx_app_select(', '@nxpq_run(', '@nx_app_begin('))
        print(mode, label, 'libpq', count, 'bytes', exe.stat().st_size)
        return exe

    assert 'naxus migrate' in run(cli, '--help').stdout
    for mode, flags in [('debug', []), ('release', ['--release'])]:
        entry = work / 'main.nx'
        (work / 'snapshot.nx').write_text(
            "import { PgProjection } from '@naxus/orm/pg-projection';\nstruct Snapshot { view: PgProjection; }\n")
        for label, source in [('plain', PLAIN), ('imports', IMPORTS + PLAIN), ('dead', IMPORTS + DEAD),
                              ('unused-layout', IMPORTS + SNAPSHOT + PLAIN)]:
            entry.write_text(source)
            binary = build(label, entry)
            assert run(binary).stdout == 'ok\n'
            assert binary.read_bytes() == (work / mode / 'plain/naxus').read_bytes()
            ir = (binary.parent / 'main.ll').read_text()
            assert '%row.Pg' not in ir and '%row.Snapshot' not in ir
        entry.write_text(IMPORTS + SNAPSHOT + LIVE)
        used = build('live-layout', entry)
        assert run(used).stdout == '7\n'
        ir = (used.parent / 'main.ll').read_text()
        assert '%row.PgProjection = type' in ir and '%row.Snapshot = type' in ir
        # SQL and row generation require files, but no connection or DB client.
        gen = build('generator', ROOT / 'scripts/bootstrap/fixtures/pg-queries/main.nx')
        directory = gen.parent
        (directory / 'generated').mkdir()
        run(gen, cwd=directory)
        assert (directory / 'generated/shelf-query.nx').is_file()
        migration = build('migration', sdk / 'lib/migrate/main.nx', 1) if with_pq else None
        check_history(sdk, work / mode, run, build, migration)
        check_files(work / mode, run, build)
        check_source(sdk, work / mode, run, flags)
        check_cache(sdk, work / mode, mode, flags)
    if with_pq:
        links(run(cli, 'migrate', 'init', 'library'), 1)
        assert (work / 'migrations/namespace').read_text() == 'library'
        assert (work / 'migrations/schema.nx').is_file()
        assert 'db pull' in run(cli, 'db', '--help').stdout
        run(cli, 'migrate', 'invalid', code=2)
        print('Migration CLI, db dispatch and status codes OK')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Enable assertions')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    parser.add_argument('--libpq', action='store_true', help='also build and run the optional Migration CLI')
    args = parser.parse_args()
    sdk = args.sdk.resolve(strict=True)
    installed(sdk)
    check_boundaries(sdk)
    with TemporaryDirectory(prefix='SDK test ') as folder:
        verify(sdk, Path(folder).resolve(), args.libpq)
