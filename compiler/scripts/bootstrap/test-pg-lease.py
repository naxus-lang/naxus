"""Check transaction-scoped expression builders against an isolated real server."""
from pathlib import Path
from runpy import run_path
from shutil import copytree
from tempfile import TemporaryDirectory
import os
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
PG = run_path(str(ROOT / 'scripts/test-web-pg.py'))
SOURCE = Path(__file__).parent / 'fixtures/pg-lease'
EXPECTED = [
    '0', 'Ada Ada Grace Lin', 'committed', '1', 'Lin',
    'Lin', 'Ada Ada Grace Lin', 'failed 22012', 'rolled-back', '1', 'Lin',
    'Lin', 'Ada Ada Grace Lin', 'failed 57014', 'rolled-back', '1', 'Lin',
]


def verify(sdk, work, port):
    source = work / 'app'
    copytree(SOURCE, source)
    main = source / 'main.nx'
    compiler = sdk / 'bin/naxus-compiler'
    with PG['cluster'](port) as (env, sql):
        sql("ALTER SYSTEM SET log_line_prefix = '%p %x %a '")
        sql("SELECT pg_reload_conf()")
        PG['eventually'](lambda: sql('SHOW log_line_prefix') == '%p %x %a')
        sql("ALTER ROLE postgres SET log_statement = 'all'")
        sql("CREATE TABLE users(id integer PRIMARY KEY, name text UNIQUE NOT NULL)")
        sql("CREATE ROLE visitor LOGIN; GRANT SELECT ON users TO visitor; "
            "REVOKE CREATE ON SCHEMA public FROM PUBLIC; CREATE SCHEMA forbidden; "
            "GRANT USAGE, CREATE ON SCHEMA forbidden TO visitor")
        log = Path(env['PGHOST']) / 'server.log'
        main.write_text(main.read_text().replace('host=/private/naxus-test-socket',
                                                  f"host={env['PGHOST']} port={port}"))
        for mode, flags in [('debug', []), ('release', ['--release'])]:
            dest = work / mode
            subprocess.run([compiler, 'build', main, sdk, dest, *flags], check=True, timeout=60)
            ir = (dest / 'main.ll').read_text()
            assert not any(x in ir for x in ('@nx_app_select', '@nxpq_', '@nx_app_begin'))
            assert '@nx_resource_take(' in ir and '@nx_resource_store(' in ir
            sql('TRUNCATE users')
            start = log.stat().st_size
            p = subprocess.run([dest / 'naxus'], env=env, timeout=12, capture_output=True, text=True)
            assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)
            rows = p.stdout.splitlines()
            stamps = [tuple(line.split('/')) for line in rows if re.fullmatch(r'\d+/\d+', line)]
            results = [line for line in rows if not re.fullmatch(r'\d+/\d+', line)]
            assert results == EXPECTED + [
                'outer', 'Lin', 'invalid', 'committed', 'outer', 'rolled-back',
                'Lin', 'discard', 'Lin', 'discard', 'failed', 'invalid',
                'Lin', 'discard', 'column', 'rolled-back', 'Lin', 'committed',
                'Lin', 'committed', 'denied', 'invalid', 'rolled-back',
            ], (mode, rows)
            assert len(stamps) == 7 and stamps[0] == stamps[2], stamps
            assert all(a != b for a, b in zip(stamps[0], stamps[1])), stamps
            assert len({pid for pid, _ in stamps[3:6]}) == 3, stamps
            assert stamps[5][0] == stamps[6][0] and stamps[5][1] != stamps[6][1], stamps
            assert sql('SELECT * FROM users') == '1|Lin'
            PG['eventually'](lambda: sql("SELECT count(*) FROM pg_stat_activity WHERE application_name IN ('lease37','nested37','recovery37','reader37')") == '0')
            trace = log.read_bytes()[start:].decode()
            lines = [line for line in trace.splitlines() if ' lease37 ' in line]
            assert len({line.split()[0] for line in lines}) == 1, lines
            commands = [re.split(r'(?:statement|execute <unnamed>): ', l)[-1] for l in lines]
            assert sum(v.startswith("BEGIN;") for v in commands) == 3, lines
            assert commands.count("COMMIT") == 1 and commands.count("ROLLBACK") == 2, lines
            assert commands.count("DISCARD ALL") == 3, lines
            assert sum(v.startswith('SELECT id,name FROM users') for v in commands) == 9, lines
            assert sum(v.startswith('INSERT INTO users') for v in commands) == 6, lines
            assert sum(v.startswith('UPDATE users') for v in commands) == 5, lines
            tx = [line.split()[1] for line in lines if 'SELECT id,name FROM users' in line]
            assert len(set(tx[1::3])) == 3 and tx[1::3] == tx[2::3] and '0' not in tx[1::3], tx
            print(mode, 'reuse, nested isolation, rollback, disconnect, column and role checks OK')

            # An exception inside the child after an INSERT bypasses finish.
            # The local reservation must discard the connection and its write.
            sql("TRUNCATE users")
            query = source / 'pg-query.nx'
            original = query.read_text()
            query.write_text(original.replace("    let result = new List<UserRow> {};",
                '    if (bind) { throw new PgIndexError { offset: 1, phase: "after-write" }; }\n'
                '    let result = new List<UserRow> {};'))
            try:
                target = work / (mode + '-throw')
                subprocess.run([compiler, 'build', main, sdk, target, *flags], check=True, timeout=60)
                start = log.stat().st_size
                error = subprocess.run([target / 'naxus'], env=env, timeout=12, capture_output=True, text=True)
                assert error.returncode == 1, (error.returncode, error.stdout, error.stderr)
                PG['eventually'](lambda: sql("SELECT count(*) FROM pg_stat_activity WHERE application_name='lease37'") == '0')
                trace = log.read_bytes()[start:].decode()
                assert trace.count('INSERT INTO users') == 1 and 'COMMIT' not in trace, trace
                assert sql('SELECT count(*) FROM users') == '0'
                print(mode, 'child exception discarded the uncommitted connection OK')
            finally:
                query.write_text(original)


if __name__ == '__main__':
    with TemporaryDirectory() as temp:
        verify(Path(sys.argv[1]).resolve(), Path(temp), int(os.getenv('NAXUS_TEST_PG_PORT', '56439')))
