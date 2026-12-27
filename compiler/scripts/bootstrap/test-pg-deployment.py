"""Run the Migration CLI against a fresh, socket-only PostgreSQL cluster."""
import hashlib
import select
import socket
import time
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
cluster = run_path(str(HERE.parent / 'test-web-pg.py'))['cluster']
ROLE = 'naxus_migrate_demo'
DEV = 'naxus_dev_scratch'
LIVE = 'release_demo'
TABLE = 'library."Example"'
LOG = 'naxus_migration.history'


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def setup(sql):
    sql(f'CREATE ROLE {ROLE} LOGIN; CREATE ROLE naxus_observer LOGIN; CREATE ROLE replay LOGIN; CREATE ROLE writer LOGIN')
    sql('CREATE DATABASE naxus_shadow_cli OWNER replay')
    for name in (LIVE, DEV, 'existing'):
        sql(f'CREATE DATABASE {name} OWNER {ROLE}')


class Project:
    def __init__(self, sdk, root, env):
        self.sdk, self.root = sdk, root
        self.cli = sdk / 'bin/naxus'
        self.dir = root / 'migrations'
        self.service = root / 'services'
        self.env = {k: v for k, v in env.items() if not k.startswith('NAXUS_')}
        self.env.update(PGSERVICEFILE=str(self.service))
        self.select(LIVE)

    def select(self, db, role=ROLE, reader='naxus_observer', host=None):
        self.db = db
        self.service.write_text(
            f'[naxus_observe]\nuser={reader}\ndbname={db}\n'
            f'[naxus_migrate]\nuser={role}\ndbname={db}\nhost={host or self.env["PGHOST"]}\n'
            '[naxus_shadow]\nuser=replay\ndbname=naxus_shadow_cli\n')

    def sql(self, query, user='postgres', db=None):
        return subprocess.check_output(['psql', '-XqAt', '-v', 'ON_ERROR_STOP=1', '-d', db or self.db,
                                        '-U', user, '-c', query], env=self.env, text=True).strip()

    def compile(self, profile):
        out = self.root / profile
        subprocess.run([self.sdk/'bin/naxus-compiler', 'build', self.sdk/'lib/migrate/main.nx', self.sdk, out,
                        *(['--release'] if profile == 'release' else [])], cwd=self.root, check=True)
        ir = (out/'main.ll').read_text()
        assert '@PQexecParams(' in ir and '@nxpq_open(' not in ir and '@nx_app_select(' not in ir
        self.runner = out/'naxus'
        assert subprocess.check_output(['otool','-L',self.runner],text=True).count('libpq.') == 1

    def command(self, args):
        cmd = args.split()
        if cmd[0] != 'db':
            cmd.insert(0, 'migrate')
        if hasattr(self, 'runner') and cmd[1] in ('status', 'deploy', 'baseline', 'resolve', 'reset', 'pull'):
            return [self.runner, *cmd]
        return [self.cli, *cmd]

    def run(self, args, expected='ok', success=True, contains=()):
        p = subprocess.run(self.command(args), env=self.env, cwd=self.root, text=True,
                           capture_output=True, timeout=40)
        print(self.db, args, p.returncode, p.stdout.strip().splitlines()[-1:], flush=True)
        assert (p.returncode == 0) == success and expected in p.stdout, (args, expected, p)
        for item in contains:
            assert item in p.stdout, (args, item, p)
        return p.stdout

    def fail(self, args, expected, *contains):
        return self.run(args, expected, False, contains)

    def approve(self, version, source, parent='-'):
        (self.dir / 'versions' / (version + '.sql')).write_text(source)
        with (self.dir / 'approved').open('a') as f:
            f.write(f'{version} {parent} {digest(source)} transaction\n')

    def history(self):
        return self.sql(f"SELECT version,attempt,state,failure FROM {LOG} ORDER BY seq")


def initial(c):
    c.run('init library')
    c.fail('init library', 'createDirectory')
    c.run('status')
    c.run('diff', contains=['candidate CREATE TABLE "library"."Example" ();'])
    created = c.run('dev --create-only v1')
    source = (c.dir / 'drafts/v1.sql').read_text()
    assert f'v1 - {digest(source)} transaction' in created
    c.fail('dev --create-only v1', 'openWrite')
    assert c.sql("SELECT to_regnamespace('library'),to_regnamespace('naxus_migration')") == '|'
    c.approve('v1', source)
    c.fail('status', 'pending v1')
    c.run('deploy', contains=['applied v1'])
    assert c.history() == 'v1|1|applied|'
    c.run('deploy')
    assert c.sql(f"SELECT count(*) FROM {LOG} WHERE sha256='{digest(source)}' AND started<=finished") == '1'
    c.run('status', contains=['applied v1'])
    assert 'candidate' not in c.run('diff')
    c.run('db pull', contains=['migrations/pulled.nx'])
    return source


def privileges(c):
    for name in (LIVE, DEV, 'existing'):
        c.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE {ROLE} GRANT USAGE ON SCHEMAS TO naxus_observer; '
              f'ALTER DEFAULT PRIVILEGES FOR ROLE {ROLE} GRANT SELECT ON TABLES TO naxus_observer', db=name)



def boundaries(c, source):
    c.fail('db pull', 'openWrite')
    pulled = c.dir / 'pulled.nx'
    declaration = c.dir / 'schema.nx'
    original = declaration.read_text()
    declaration.write_text(pulled.read_text())
    assert 'candidate' not in c.run('diff')
    declaration.write_text('this cannot compile')
    c.run('deploy')
    declaration.write_text(original)
    c.fail('db push --no-history --confirm ' + LIVE, 'denied')
    c.fail('reset --confirm ' + LIVE, 'denied')
    c.fail('dev --confirm ' + LIVE, 'denied')
    c.select(LIVE, role='writer')
    c.fail('deploy', 'denied')
    c.select(LIVE, role='postgres', reader=ROLE)
    c.fail('deploy', 'denied')
    c.fail('status', 'denied')
    c.select(LIVE)
    assert c.sql("SELECT has_table_privilege('writer','naxus_migration.history','UPDATE')") == 'f'
    assert c.sql("SELECT has_table_privilege('naxus_observer','naxus_migration.history','UPDATE')") == 'f'
    c.sql(f'ALTER TABLE {TABLE} ADD COLUMN unmanaged text', ROLE)
    c.fail('deploy', 'drift extra column Example.unmanaged')
    c.fail('diff', 'drift extra column Example.unmanaged')
    c.sql(f'ALTER TABLE {TABLE} DROP COLUMN unmanaged', ROLE)
    c.sql(f'CREATE INDEX partial ON {TABLE}(label) WHERE label IS NOT NULL', ROLE)
    c.fail('db pull', 'unsupported index')
    c.fail('deploy', 'drift')
    c.sql('DROP INDEX library.partial', ROLE)

    manifest = c.dir / 'approved'
    old = manifest.read_text()
    v1 = c.dir / 'versions/v1.sql'
    v1.write_text(source + '-- changed\n')
    c.fail('deploy', 'history-checksum')
    manifest.write_text(old.replace(digest(source), digest(v1.read_text())))
    c.fail('status', 'history-mismatch')
    manifest.write_text('')
    c.fail('deploy', 'history-length')
    v1.unlink()
    c.fail('deploy', 'history-mismatch')
    v1.write_text(source)
    manifest.write_text(old.replace('v1 -', 'v1 v0'))
    c.fail('deploy', 'history-parent')
    manifest.write_text(old.replace('transaction', 'outside'))
    c.fail('deploy', 'nontransactional')
    manifest.write_text(old)
    for bad, expected in [('COMMIT;\n', 'history-statement'), ('CREATE INDEX CONCURRENTLY x ON y (z);\n', 'nontransactional'),
                          ('-- comment\rCOMMIT;\n', 'history-syntax'), ('CREATE TABLE foo(); COMMIT;\n', 'history-syntax')]:
        c.approve('v2', bad, 'v1')
        c.fail('deploy', expected)
        (c.dir/'versions/v2.sql').unlink()
        manifest.write_text(old)
    c.sql(f'GRANT UPDATE(state) ON {LOG} TO naxus_observer')
    c.fail('status', 'denied')
    c.sql(f'REVOKE UPDATE(state) ON {LOG} FROM naxus_observer')
    c.sql(f"INSERT INTO {TABLE}(label) VALUES('preserve')")
    c.approve('v2', 'ALTER TABLE "library"."Example" DROP COLUMN "label";\n'
              'ALTER TABLE "library"."Example" ADD COLUMN "label" text NOT NULL;\n', 'v1')
    c.fail('deploy', 'unverified-ddl')
    assert c.sql(f'SELECT label FROM {TABLE}') == 'preserve'
    (c.dir/'versions/v2.sql').unlink()
    manifest.write_text(old)
    c.sql(f'DELETE FROM {TABLE}')
    assert c.history() == 'v1|1|applied|'
    print('pull roundtrip, independent pins, missing/changed files, DDL limits, permissions and drift OK')


def development(c, source):
    c.select(DEV)
    c.fail('deploy', 'denied')
    c.fail('db push --no-history --confirm wrong', 'confirmation')
    c.fail('reset', 'naxus migrate')
    c.run('db push --no-history --confirm ' + DEV)
    assert c.sql("SELECT to_regnamespace('naxus_migration') IS NULL") == 't'
    c.fail('dev --confirm ' + DEV, 'drift')
    c.run('reset --confirm ' + DEV, contains=['reset library', 'applied v1'])
    assert c.history() == 'v1|1|applied|'
    c.run('dev --confirm ' + DEV)
    c.fail('db push --no-history --confirm ' + DEV, 'already-managed')
    c.sql(f"INSERT INTO {TABLE}(label) VALUES('test')")
    c.run('reset --confirm ' + DEV)
    assert c.sql(f'SELECT count(*) FROM {TABLE}') == '0'
    c.sql(f'DELETE FROM {LOG}')
    c.fail('status', 'history-gap')
    c.fail('dev --confirm ' + DEV, 'history-gap')
    c.sql(f'DROP TABLE {LOG}')
    c.fail('dev --confirm ' + DEV, 'history-invalid')
    c.select('existing')
    c.sql(source + f"INSERT INTO {TABLE}(label) VALUES('keep')", ROLE)
    c.sql(f'ALTER TABLE {TABLE} ALTER COLUMN label DROP NOT NULL', ROLE)
    c.fail('baseline v1', 'drift')
    assert c.sql("SELECT to_regnamespace('naxus_migration') IS NULL") == 't'
    c.sql(f'ALTER TABLE {TABLE} ALTER COLUMN label SET NOT NULL', ROLE)
    c.run('baseline v1')
    c.run('deploy')
    c.fail('baseline v1', 'already-managed')
    assert c.history() == 'v1|1|baseline|'
    assert c.sql(f'SELECT label FROM {TABLE}') == 'keep'
    c.select(LIVE)
    print('disposable push/reset/dev gates, deleted journal, baseline matched with data intact OK')



def rejected_commit(c):
    # A server error on COMMIT is distinct from losing the positive reply.
    # The deferred constraint is on a private test table, not the journal.
    c.sql("""CREATE TABLE public.hold(id integer);
        GRANT INSERT ON public.hold TO naxus_migrate_demo;
        CREATE FUNCTION public.queue_rejection() RETURNS event_trigger LANGUAGE plpgsql AS $$
        BEGIN INSERT INTO public.hold VALUES(1); END $$;
        CREATE FUNCTION public.reject_commit() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'deferred'; END $$;
        CREATE CONSTRAINT TRIGGER deny AFTER INSERT ON public.hold DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION public.reject_commit();
        CREATE EVENT TRIGGER stage_rejection ON ddl_command_end WHEN TAG IN ('ALTER TABLE')
        EXECUTE FUNCTION public.queue_rejection()""")
    c.fail('deploy', 'commit-P0001')
    assert c.history().endswith('v2|2|failed|commit-P0001')
    assert c.sql(f"SELECT count(*) FROM pg_attribute WHERE attrelid='{TABLE}'::regclass AND attname='note'") == '0'
    assert c.sql("SELECT count(*) FROM public.hold") == '0'
    c.sql('DROP EVENT TRIGGER stage_rejection')
    c.run('resolve --rolled-back v2')
    print('explicit COMMIT rejection recorded after confirmed rollback')


def failure(c):
    c.approve('v2', 'ALTER TABLE "library"."Example" ADD COLUMN "note" text;\n'
              'ALTER TABLE "library"."Example" ADD COLUMN "tail" text;\n', 'v1')
    c.approve('v3', 'CREATE INDEX "label_idx" ON "library"."Example" ("label");\n', 'v2')
    # Fail the second DDL only on the target. The first must roll back.
    c.sql("""CREATE FUNCTION public.reject_tail() RETURNS event_trigger LANGUAGE plpgsql AS $$
        BEGIN IF EXISTS (SELECT FROM pg_attribute WHERE attrelid='library."Example"'::regclass AND attname='tail')
        THEN RAISE EXCEPTION 'injected'; END IF; END $$;
        CREATE EVENT TRIGGER fail_tail ON ddl_command_end WHEN TAG IN ('ALTER TABLE') EXECUTE FUNCTION public.reject_tail()""")
    c.fail('deploy', 'ddl-P0001')
    assert c.history().endswith('v2|1|failed|ddl-P0001')
    assert c.sql(f"SELECT count(*) FROM pg_attribute WHERE attrelid='{TABLE}'::regclass AND attname='note'") == '0'
    assert c.sql(f"SELECT count(*) FROM {LOG} WHERE state='failed' AND finished>=started") == '1'
    c.sql('DROP EVENT TRIGGER fail_tail')
    c.fail('deploy', 'resolve-required')
    c.fail('resolve --applied v2', 'drift')
    c.fail('resolve --rolled-back v3', 'resolve-version')
    c.run('resolve --rolled-back v2')
    rejected_commit(c)
    c.run('deploy', contains=['applied v2', 'applied v3'])
    assert c.history().splitlines() == ['v1|1|applied|', 'v2|1|rolled-back|ddl-P0001',
                                        'v2|2|rolled-back|commit-P0001', 'v2|3|applied|', 'v3|1|applied|']
    c.run('deploy')
    c.fail('resolve --rolled-back v2', 'not-failed')
    print('transaction rollback, failure journal, explicit retry and ordered deployment OK')



def race(c):
    # A writer is still in flight after the clean read-only preflight.
    unique = 'CREATE UNIQUE INDEX "label_key" ON "library"."Example" ("label");'
    declaration = c.dir/'schema.nx'
    original = declaration.read_text()
    declaration.write_text(original.replace('    keys.add', '''    columns.add(this.schema.column("Example", "note", "text", true, ""));
    columns.add(this.schema.column("Example", "tail", "text", true, ""));
    keys.add(this.schema.key("Example", "label_idx", "index", "label", ""));
    keys.add(this.schema.key("Example", "label_key", "unique", "label", ""));
    keys.add'''))
    c.sql(f"INSERT INTO {TABLE}(label) VALUES('same')")
    c.fail('dev --create-only v4', 'review ' + unique)
    (c.dir/'review').write_text(unique + '\n')
    c.run('dev --create-only v4')
    source = (c.dir/'drafts/v4.sql').read_text()
    assert source.strip() == unique, source
    c.approve('v4', source, 'v3')
    c.sql(f'GRANT USAGE ON SCHEMA library TO writer; GRANT INSERT ON {TABLE} TO writer')
    writer = subprocess.Popen(['psql', '-XqAt', '-U', 'writer', '-d', c.db, '-v', 'ON_ERROR_STOP=1'],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=c.env, text=True)
    with writer:
        writer.stdin.write(f"BEGIN; INSERT INTO {TABLE}(id,label) VALUES (50,'same'); SELECT 1;\n")
        writer.stdin.flush()
        assert writer.stdout.readline().strip() == '1'
        with subprocess.Popen(c.command('deploy'), env=c.env, cwd=c.root, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                for _ in range(120):
                    if c.sql(f"SELECT count(*) FROM pg_stat_activity WHERE usename='{ROLE}' AND wait_event_type='Lock'") == '1':
                        break
                    time.sleep(.01)
                else:
                    raise AssertionError('no lock wait')
                assert c.history().endswith('v4|1|started|')
                c.fail('deploy', 'locked')
            finally:
                writer.communicate('COMMIT;\n', timeout=5)
            out, err = process.communicate(timeout=10)
            assert process.returncode == 1 and 'unsafe duplicate' in out, (out, err)
    assert c.history().endswith('v4|1|failed|unsafe')
    c.sql(f'DELETE FROM {TABLE} WHERE id=50')
    c.run('resolve --rolled-back v4')
    c.run('deploy')
    assert c.history().endswith('v4|2|applied|')
    assert 'candidate' not in c.run('diff')
    print('concurrent writer, visible start, second deploy excluded, recheck after lock and retry OK')


def cut_commit(c, timing, expected, success=False):
    # A one-shot Unix-socket test relay. Drop a COMMIT on its way in or
    # the server's positive response on the way out. Reconnection goes
    # through the same relay, but without fault injection.
    filename = '.s.PGSQL.' + c.env['PGPORT']
    server = str(Path(c.env['PGHOST'])/filename)
    with TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(Path(tmp)/filename))
        listener.listen(2)
        listener.settimeout(5)
        c.select(LIVE, host=tmp)
        with subprocess.Popen(c.command('deploy'), cwd=c.root, env=c.env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            first, _ = listener.accept()
            with first, socket.socket(socket.AF_UNIX) as backend:
                backend.connect(server)
                commit = False
                while True:
                    ready = select.select([first, backend], [], [], 6)[0]
                    assert ready
                    src = ready[0]
                    packet = src.recv(65536)
                    assert packet, (timing, process.poll())
                    if src is first:
                        if b'COMMIT\x00' in packet:
                            commit = True
                            if timing == 'before':
                                break
                        backend.sendall(packet)
                    else:
                        if commit and b'COMMIT\x00' in packet:
                            break
                        first.sendall(packet)
            if timing == 'drift':
                c.sql(f'ALTER TABLE {TABLE} ADD COLUMN unexpected text', ROLE)
            second, _ = listener.accept()
            queries = b''
            with second, socket.socket(socket.AF_UNIX) as backend:
                backend.connect(server)
                while True:
                    ready = select.select([second, backend], [], [], 6)[0]
                    assert ready
                    src = ready[0]
                    packet = src.recv(65536)
                    if not packet:
                        break
                    if src is second:
                        queries += packet
                        backend.sendall(packet)
                    else:
                        second.sendall(packet)
            out, err = process.communicate(timeout=10)
            assert (process.returncode == 0) == success and out.strip().endswith(expected), (timing, out, err)
            assert b'pg_try_advisory_lock' in queries and b'FROM naxus_migration.history' in queries
            assert b'pg_get_indexdef' in queries and b'ALTER TABLE' not in queries
            assert queries.index(b'pg_try_advisory_lock') < queries.index(b'FROM naxus_migration.history')
            print('disconnect', timing, '->', expected, 'lock, history and catalog rechecked, no replay')
    c.select(LIVE)


def outages(c):
    def extra(v):
        source = f'ALTER TABLE "library"."Example" ADD COLUMN "extra{v}" text;\n'
        c.approve('v'+str(v), source, 'v'+str(v-1))
        return source
    extra(5)
    extra(6)
    cut_commit(c, 'after', 'recovered-pending')
    assert c.history().endswith('v5|1|applied|')
    cut_commit(c, 'before', 'interrupted')
    assert c.history().endswith('v6|1|started|')
    c.fail('deploy', 'resolve-required')
    c.fail('resolve --applied v6', 'drift')
    c.run('resolve --rolled-back v6')
    cut_commit(c, 'after', 'recovered', True)
    assert c.history().endswith('v6|2|applied|')
    extra(7)
    source = extra(8)
    cut_commit(c, 'drift', 'unknown')
    assert c.history().endswith('v7|1|applied|')
    c.fail('deploy', 'drift')
    c.sql(f'ALTER TABLE {TABLE} DROP COLUMN unexpected', ROLE)
    cut_commit(c, 'before', 'interrupted')
    c.sql(source, ROLE)
    c.fail('resolve --rolled-back v8', 'drift')
    c.run('resolve --applied v8')
    c.run('deploy')
    assert c.history().endswith('v8|1|resolved|')
    c.sql(f"UPDATE {LOG} SET state='baseline' WHERE version='v1'")
    c.fail('status', 'history-mismatch')
    c.sql(f"UPDATE {LOG} SET state='applied' WHERE version='v1'")
    c.run('status')
    c.sql(f"UPDATE {LOG} SET sha256=repeat('0',64) WHERE version='v3'")
    c.fail('deploy', 'history-mismatch')
    c.sql(f"DELETE FROM {LOG} WHERE version='v3'")
    c.fail('status', 'history-gap')
    assert c.sql("SELECT to_regnamespace('library') IS NULL", db='naxus_shadow_cli') == 't'
    assert c.sql(f"SELECT count(*) FROM pg_stat_activity WHERE usename IN ('replay','naxus_observer','{ROLE}')") == '0'
    print('unknown outcome stops next version, explicit forward repair, DB hash/row damage and connection release OK')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Enable assertions')
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp, cluster(52964) as (env, sql):
        setup(sql)
        project = Project(sdk, Path(tmp).resolve(), env)
        privileges(project)
        first = initial(project)
        project.compile('debug')
        boundaries(project, first)
        development(project, first)
        failure(project)
        project.compile('release')
        race(project)
        outages(project)
        print('private cluster OK')
