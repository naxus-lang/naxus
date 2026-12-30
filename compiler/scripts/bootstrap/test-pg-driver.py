"""Compare the standard driver on a private PostgreSQL socket, without legacy projections."""
from http.client import HTTPConnection
from pathlib import Path
from runpy import run_path
from shutil import copytree
from tempfile import TemporaryDirectory
import os
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
PG = run_path(str(ROOT / 'scripts/test-web-pg.py'))
SOURCE = (Path(__file__).parent / 'fixtures/pg-boundary/driver.nx').read_text()
CASES = {
    'array-input': 'committed', 'single-null': 'committed', 'invalid-float': 'double//',
    'pin': 'committed', 'deferred': 'duplicate/23505/delayed_id_key',
    'rows': 'committed', 'arrays': 'committed', 'optional': 'committed', 'both': 'committed',
    'bad-width': 'columns//', 'bad-order': 'column//', 'bad-name': 'column//',
    'bad-type': 'column//', 'bad-empty': 'column//', 'bad-null': 'null//',
    'nested': 'array//', 'zero': 'committed', 'begin': 'invalid//',
    'duplicate': 'duplicate/23505/audit_pkey', 'fk': 'foreign-key/23503/child_note_fkey',
    'retry': 'retryable/40001/', 'rollback': 'rolled-back//', 'commit': 'committed',
    'read-root': 'denied//', 'read-missing': 'denied//', 'read-grant': 'denied//',
    'read-count': 'committed', 'read': 'committed', 'read-write': 'failed/25006/', 'wrong-encoding': 'encoding//',
    'discard': 'rolled-back//', 'misplaced': 'failed//', 'guard': 'ok',
    'unconfirmed': 'ok', 'multi-ok': 'committed', 'multi-rollback': 'rolled-back//',
    'multi-name': 'column//', 'multi-null': 'null//',
    'settings': 'committed', 'two-statements': 'failed/42601/',
}
DDL = """
CREATE TABLE audit(note text PRIMARY KEY, pid int);
INSERT INTO audit VALUES ('fixed');
CREATE TABLE delayed(id int UNIQUE DEFERRABLE INITIALLY DEFERRED);
CREATE TABLE child(note text REFERENCES audit);
CREATE FUNCTION retry_test() RETURNS int LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'serialization failure' USING ERRCODE='40001'; END$$;
CREATE SCHEMA lib;
CREATE TABLE lib.books(id int);
INSERT INTO lib.books VALUES (7);
CREATE ROLE reader LOGIN;
GRANT USAGE ON SCHEMA lib TO reader;
CREATE TABLE lib."Odd""Table"(id int);
INSERT INTO lib."Odd""Table" VALUES (7),(8);
GRANT SELECT ON lib.books, lib."Odd""Table" TO reader;
CREATE SCHEMA writable;
CREATE TABLE writable.books(id int);
GRANT USAGE ON SCHEMA writable TO reader;
GRANT SELECT, UPDATE(id) ON writable.books TO reader;
"""
POOLS = """
    if (key.startsWith("interrupt-")) {
      d.single("INSERT INTO audit(note) VALUES ($1)", key);
      d.command("SELECT 7 AS id");
      d.expect("id", 23, false);
      d.command("SELECT 8 AS id FROM pg_sleep(30)");
      d.expect("id", 23, false);
    }
    if (key.startsWith("pool-")) {
      let number = 1;
      if (key == "pool-low") { number = 0 - 1; }
      if (key == "pool-high") { number = 2; }
      if (key == "pool-read") { schema = "lib"; }
      if (key == "pool-read") { info = "dbname=postgres user=reader application_name=nx_secondary"; }
      else { info = "dbname=postgres user=postgres application_name=nx_secondary"; }
      if (key == "pool-mismatch") { info = info + "_wrong"; }
      d.command("SELECT current_user::text AS role");
      d.expect("role", 25, false);
      let second = new PgAsync { info: info };
      let state = second.runInPool(d, schema, false, 2, 2, 2000, 2000, number);
      if (state != "committed") { return state; }
      return d.cell(0, 0).text;
    }
"""
CONTROLLER = """import { Controller, Post, HttpRequest } from '@naxus/http';
import { Driver } from './driver.nx';
@Controller("/api")
class ApiController {
  constructor(private driver: Driver) {}
  @Post("/check")
  async check(req: HttpRequest) {
    let result = this.driver.check(req.body);
    return Http.ok(result);
  }
}
"""


def shared_policy(sdk):
    orm = sdk / 'packages/@naxus/orm'
    protocol = (orm / 'pg-protocol.nx').read_text()
    starts = [line.strip() for line in protocol.splitlines() if 'PQsendQuery(' in line]
    assert len(starts) == 2 and all('PQsendQuery(db, "BEGIN' in line for line in starts), starts
    for path in ('pg-sync.nx', 'async/pg-async.nx'):
        driver = (orm / path).read_text()
        for method in ('configure', 'send', 'receive', 'drained'):
            assert driver.count('protocol.' + method + '(') == 1, (path, method)
        for method in ('operation', 'failureAt', 'outcomeFor'):
            assert driver.count('data.' + method + '(') == 1, (path, method)
        for api in ('PQparameterStatus', 'PQsendQueryParams', 'PQsendPrepare', 'PQsendQueryPrepared',
                    'PQresultStatus', 'PQfname', 'PQftype', 'PQtransactionStatus', 'PQcmdStatus'):
            assert api + '(' in protocol and api not in driver, (path, api)
        for method in ('session', 'inspect', 'matches', 'append', 'drained'):
            assert 'data.' + method + '(' in protocol and 'data.' + method + '(' not in driver
        assert 'data.publish(' not in driver and 'UTF8' not in driver and '"off"' not in driver


def build(sdk, work, workers, flags, port):
    src = work / 'src'
    code = SOURCE.replace('host=/private/naxus-test-socket ', '')
    if workers:
        copytree(ROOT / 'examples/web', src)
        code = code.replace('PgSync', 'PgAsync').replace('orm/pg-sync', 'orm/async/pg-async')
        code = code.replace('run(d, schema, rollback)', 'run(d, schema, rollback, 2, 2, 2000, 2000)')
        code = code.replace('    let rollback = false;', '    let rollback = false;' + POOLS)
        (src / 'api-controller.nx').write_text(CONTROLLER)
        for file, old, new in [('main', 'listen(19084)', f'listen({port})'),
                               ('http-config', 'limits(4,', f'limits({workers},')]:
            path = src / (file + '.nx')
            assert old in path.read_text()
            path.write_text(path.read_text().replace(old, new))
    else:
        src.mkdir()
        (src / 'main.nx').write_text("""import { Driver } from './driver.nx';
class App {
  constructor(private driver: Driver) {}
  run() {
""" + ''.join(f'    console.log(this.driver.check("{k}"));\n' for k in CASES) +
            '    return 0.0;\n  }\n}\n')
    (src / 'driver.nx').write_text(code)
    dest = work / 'out'
    subprocess.run([sdk/'bin/naxus-compiler', 'build', src/'main.nx', sdk, dest, *flags],
                   cwd=work, check=True, timeout=60)
    ir = (dest / 'main.ll').read_text()
    for name in ('PQsendQueryParams', 'PQclear', 'PQfinish', 'PQresultErrorField', 'PQftype'):
        assert '@' + name + '(' in ir
    for name in ('nxpq_run', 'nx_app_select', 'nx_app_begin'):
        assert name not in ir
    assert ('@PQconnectdb(' in ir) == (not workers)
    return dest / 'naxus'


def interruptions(port, sql, send):
    # Observe the second SELECT in this private cluster before interrupting
    # the backend. Neither the inserted row nor the first result may escape.
    active = """FROM pg_stat_activity WHERE application_name='nx_driver'
                AND state='active' AND query='SELECT 8 AS id FROM pg_sleep(30)'"""
    for key, control, outcomes in (
        ('cancel', 'pg_cancel_backend', ('failed/57014/',)),
        ('disconnect', 'pg_terminate_backend', ('failed/57P01/', 'failed//')),
        ('deadline', None, ('cancelled//',)),
    ):
        conn = HTTPConnection('127.0.0.1', port, timeout=6)
        try:
            conn.request('POST', '/api/check', 'interrupt-' + key)
            PG['eventually'](lambda: sql('SELECT count(*) ' + active) == '1')
            pid = int(sql('SELECT pid ' + active))
            if control:
                assert sql(f'SELECT {control}(pid) ' + active) == 't'
            reply = conn.getresponse()
            value = reply.read().decode()
            assert reply.status == 200 and value in outcomes, (key, reply.status, value)
        finally:
            conn.close()
        PG['eventually'](lambda: sql(f'SELECT count(*) FROM pg_stat_activity WHERE pid={pid}') == '0')
        assert sql("SELECT count(*) FROM audit WHERE note LIKE 'interrupt-%'") == '0'
        assert send('zero') == 'committed'
    print('second SELECT cancelled, disconnected or expired, rollback and reconnect OK')


def verify(sdk, flags):
    shared_policy(sdk)
    with PG['cluster'](52543) as (env, sql):
        sql(DDL)
        print('driver', sql('SHOW server_version'), flags, flush=True)
        for workers in (0, 1, 4):
            sql("DELETE FROM audit WHERE note <> 'fixed'")
            with TemporaryDirectory() as tmp:
                work = Path(tmp).resolve()
                with socket.socket() as reserve:
                    reserve.bind(('127.0.0.1', 0))
                    port = reserve.getsockname()[1]
                    app = build(sdk, work, workers, flags, port)
                if not workers:
                    lines = subprocess.check_output([app], env=env, cwd=work, timeout=20, text=True).splitlines()
                    assert len(lines) == len(CASES), lines
                    for key, value in zip(CASES, lines):
                        assert value == CASES[key], (key, value, CASES[key])
                else:
                    server = subprocess.Popen([app], env=env, cwd=work)
                    try:
                        def send(key):
                            conn = HTTPConnection('127.0.0.1', port, timeout=5)
                            try:
                                conn.request('POST', '/api/check', key)
                                reply = conn.getresponse()
                                value = reply.read().decode()
                                assert reply.status == 200, (key, reply.status, value)
                                return value
                            finally:
                                conn.close()

                        def ready():
                            assert server.poll() is None
                            try:
                                with socket.create_connection(('127.0.0.1', port), timeout=1):
                                    return True
                            except ConnectionRefusedError:
                                return False

                        PG['eventually'](ready)
                        assert send('zero') == 'committed'
                        for key, want in CASES.items():
                            value = send(key)
                            assert value == want, (key, value, want)
                            if key in ("read-root", "read-write", "wrong-encoding"):
                                # A gate binds its first settings for the life of the server.
                                server.terminate()
                                server.wait(timeout=5)
                                server = subprocess.Popen([app], env=env, cwd=work)
                                PG["eventually"](ready)
                                if key != "read-write":
                                    assert send('zero') == 'committed'
                        assert send('read') == 'committed'
                        for key, expected in [('pool-low','invalid'), ('pool-high','invalid'),
                                              ('pool-write','postgres'), ('pool-read','reader'),
                                              ('pool-mismatch','connect'), ('pool-write','postgres'),
                                              ('read','committed'), ('zero','committed')]:
                            actual = send(key)
                            assert actual == expected, (key, actual)
                        print('two independent writer/reader pairs, invalid pools and key mismatch OK')
                        interruptions(port, sql, send)
                        sql('GRANT UPDATE(id) ON lib.books TO reader')
                        assert send('read') == 'denied//'
                        sql('REVOKE UPDATE(id) ON lib.books FROM reader')
                        assert send('read') == 'committed'
                    finally:
                        server.terminate()
                        server.wait(timeout=5)
                PG['eventually'](lambda: sql("SELECT count(*) FROM pg_stat_activity WHERE application_name IN ('nx_driver','nx_secondary')") == '0')
                assert sql('SELECT note FROM audit ORDER BY note') == "fixed\nmulti-ok\npin\n雪'); DROP TABLE audit; --𠮷"
                assert sql('SELECT count(*) FROM delayed') == '0'
                print('workers', workers, len(CASES), 'driver cases, committed rows and release OK', flush=True)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('requires assertions')
    sdk = Path(sys.argv[1]).resolve(strict=True)
    os.environ['NAXUS_SDK'] = str(sdk)
    verify(sdk, sys.argv[2:])
