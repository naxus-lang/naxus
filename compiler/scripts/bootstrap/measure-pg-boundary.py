"""macOS self-hosted SDK: python3 -B scripts/bootstrap/measure-pg-boundary.py SDK

Run from a checkout with a matching SDK and pg_config. The DB lives only in
a private temporary socket directory. LIMIT lines describe compiler coverage,
not successful tests of the features concerned.
"""
import argparse
from http.client import HTTPConnection
import os
from pathlib import Path
from runpy import run_path
from shutil import copytree
import socket
import subprocess
import time
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'scripts/bootstrap/fixtures/pg-boundary'
PG = run_path(str(ROOT / 'scripts/test-web-pg.py'))
EXAMPLES = ROOT / 'examples'


def output(*args, **kwargs):
    return subprocess.check_output(args, timeout=30, text=True, **kwargs).strip()


def replace(path, old, new):
    source = path.read_text()
    assert source.count(old) == 1, (path, old)
    path.write_text(source.replace(old, new))


def inventory(name, binary, ir):
    symbols = {line.split()[-1] for line in output('nm', binary).splitlines() if line.strip()}
    dependencies = output('otool', '-L', binary).splitlines()[1:]
    pq = any('/libpq.' in line for line in dependencies)
    calls = [fn for fn in ('PQexec', 'PQexecParams', 'PQclear', 'PQfinish', 'PQfreemem', 'nx_app_select',
                            'nx_app_begin', 'nx_app_end', 'nxpq_open') if '@'+fn+'(' in ir]
    linked = [fn for fn in ('nx_app_select', 'nxpq_run', 'nx_web_wait')
              if '_'+fn in symbols]
    print(name, 'bytes', binary.stat().st_size, 'libpq', pq, 'IR', calls, 'linked', linked)
    return pq, calls, linked


def observe(driver, sdk, entry, ir):
    result = subprocess.run([driver, 'compile', entry, sdk/'packages', ir],
                            timeout=15, capture_output=True, text=True)
    if result.returncode == 0:
        assert ir.stat().st_size
        print('IR only', ir.stem)
        return True
    diagnostic = (result.stderr + result.stdout).strip()
    assert result.returncode == 1 and not ir.exists() and diagnostic, (ir.stem, result)
    print('LIMIT', ir.stem, diagnostic.splitlines()[-1])
    return False


def compile_probes(driver, sdk, work):
    # Do not link or execute these snippets. Record admission separately from behavior.
    copytree(EXAMPLES / 'pg/schema', work / 'schema')
    (work/'record.nx').write_text('struct Record { id: int; label: string; }')
    (work/'sample-ffi.nx').write_text('''extern "C" function strlen(s: CStr): CSize;
@CountedBy("args", "n")
extern "C" function sample(n: CInt, args: CStrArray?): CInt;
extern "C" function code(n: CInt): CUInt;
extern "C" function pointer(p: Ptr<u32>): CInt;
''')

    def probe(name, imports, body, async_run=False):
        entry = work / 'main.nx'
        entry.write_text(imports + '\nclass App { ' + ('async ' if async_run else '') +
                         'run() {\n' + body + '\nreturn 0.0; } }')
        return observe(driver, sdk, entry, work / (name+'.ll'))

    record = "import { Record } from './record.nx';"
    assert probe('record', record, 'let r = new Record { id: 1, label: "a" }; console.log(r.id);')
    probe('field-count', record, 'console.log(Fields.count<Record>());')
    probe('field-name', record, 'console.log(Fields.name<Record>(0));')
    probe('schema-value', "import { Tables } from './schema/tables.nx';",
          'console.log(Tables.users.sqlIdentifier);')
    assert probe('timer', '', 'await Task.sleep(1);', True)
    ffi = "import { strlen, sample } from './sample-ffi.nx';"
    assert probe('literal', ffi, 'console.log(int(strlen("abc")));')
    assert probe('dynamic-text', ffi, 'let s = "a" + "bc"; console.log(int(strlen(s)));')
    assert probe('literal-array', ffi, 'console.log(int(sample(i32(2), cStrings("abc", null))));')
    assert probe('dynamic-array', ffi, 'let s = "abc"; console.log(int(sample(i32(2), cStrings(s, null))));')

    assert probe('unsigned', "import { code } from './sample-ffi.nx';", 'let r = code(i32(1));')
    assert probe('pointer', "import { pointer } from './sample-ffi.nx';", 'let r = pointer(null);')

    def pg(name, symbol, expr):
        imports = "import { PQconnectdb, PQexec, " + symbol + " } from '@naxus/orm/pg-ffi';"
        return probe(name, imports, '''let db = PQconnectdb("");
if (db == null) { return 1.0; }
let r = PQexec(db, "SELECT 1");
if (r == null) { return 2.0; }
let result = ''' + expr + ';')

    assert pg('row-count', 'PQntuples', 'PQntuples(r)')
    assert pg('oid', 'PQftype', 'PQftype(r, i32(0))')
    assert pg('status', 'PQresultStatus', 'PQresultStatus(r)')
    assert pg('bytes', 'PQgetvalue', 'PQgetvalue(r, i32(0), i32(0))')
    assert pg('params', 'PQexecParams',
       'PQexecParams(db, "SELECT $1::text", i32(1), null, cStrings("a"), null, null, i32(0))')


def request_methods(work, build, env, sql):
    web = copytree(EXAMPLES/'web', work/'request-src')
    copytree(FIXTURES/'http-methods', web, dirs_exist_ok=True)
    replace(web/'request-store.nx', 'host=/private/naxus-test-socket ', '')
    sql('CREATE TABLE requests (note text NOT NULL)')
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
        replace(web/'main.nx', 'listen(19084)', f'listen({port})')
        binary, (pq, calls, linked) = build('request', web, 1)
    assert pq and 'PQexecParams' in calls and 'nxpq_run' not in linked and 'nx_app_select' not in linked
    ir = (work/'request/main.ll').read_text()
    assert 'call i64 @strlen(' in ir and 'call i32 @strcmp(' in ir
    assert 'call ptr @RequestStore.save$.string(' in ir and 'call ptr @nx_app_keep(' in ir
    assert 'call void @PQfinish(' in ir and 'call void @PQclear(' in ir
    process = subprocess.Popen([binary], env=env, cwd=work)

    def send(text=None, cookie=True):
        client = HTTPConnection('127.0.0.1', port, timeout=5)
        try:
            if text is None:
                headers = {'Cookie': 'fixture=present'} if cookie else {}
                client.request('GET', '/api/health', headers=headers)
            else:
                client.request('POST', '/api/save', text.encode())
            response = client.getresponse()
            return response.status, response.read().decode()
        finally:
            client.close()

    def idle():
        return sql("SELECT count(*) FROM pg_stat_activity WHERE application_name='nx_request'") == '0'

    try:
        for _ in range(100):
            assert process.poll() is None
            try:
                assert send() == (200, 'ok')
                break
            except ConnectionRefusedError:
                time.sleep(.02)
        else:
            raise AssertionError('request server did not start')
        assert send(cookie=False) == (400, 'cookie')
        assert send('') == (400, 'empty')
        hostile = "雪'); DROP TABLE requests; --𠮷"
        assert send(hostile) == (200, 'saved:' + hostile)
        PG['eventually'](idle)
        assert sql('SELECT note FROM requests') == hostile
        for bad in ('fail', 'guard'):
            assert send(bad)[0] == 500
            PG['eventually'](idle)
            assert sql('SELECT count(*) FROM requests') == '1'
        assert send('recovered') == (200, 'saved:recovered')
        PG['eventually'](idle)
        assert sql("SELECT count(*) FROM requests WHERE note='recovered'") == '1'
        assert sql('SELECT count(*) FROM requests') == '2'
        assert send() == (200, 'ok')
        print('HTTP ordinary methods, C calls, parameters, unwind, rollback, connection release and recovery OK')
    finally:
        process.terminate()
        process.wait(timeout=5)


def projections(work, build, env, sql):
    # Use the stock server/pool with a single, deliberately non-JSON controller.
    web = copytree(EXAMPLES/'web-pg', work/'projection-src')
    copytree(FIXTURES/'projection', web, dirs_exist_ok=True)
    sql('CREATE TABLE attempts (kind text)')
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
        replace(web/'main.nx', 'listen(19085)', f'listen({port})')
        server, _ = build('projection', web)
    ir = (work/'projection/main.ll').read_text()
    # Check that unused local results did not eliminate any legacy SELECT.
    if '@nx_app_select(' in ir:
        assert ir.count('call i64 @nx_app_select(') == 8
    process = subprocess.Popen([server], env=env, cwd=work)
    try:
        for _ in range(100):
            assert process.poll() is None
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=1):
                    break
            except ConnectionRefusedError:
                time.sleep(.02)
        else:
            raise AssertionError('server did not start')
        mismatches = ('name', 'type', 'empty', 'invalid')
        for case in ('int', 'optional', 'null', 'array', *mismatches, 'recovery'):
            status, _ = PG['request'](case, port=port)
            count = sql(f"SELECT count(*) FROM attempts WHERE kind='{case}'")
            assert (status, count) in ((200, '1'), (500, '0')), (case, status, count)
            expected = 500 if case in mismatches else 200
            if case in ('int', 'invalid', 'recovery'):
                assert status == expected
            print('OK' if status == expected else 'LIMIT', 'projection', case, status, 'writes', count)
    finally:
        process.terminate()
        process.wait(timeout=5)


def measure(sdk, work, release):
    driver = sdk / 'bin/naxus-compiler'
    flags = ['--release'] if release else []
    print('release' if release else 'debug')

    trace = dict(os.environ, NAXUS_BOOTSTRAP_TRACE="1")

    def check_link(result, count):
        links = [row.split('\t') for row in result.stderr.splitlines() if row.startswith('link\t')]
        assert len(links) == 1 and links[0].count('-lpq') == count, result
        assert not any(arg.endswith(('/naxus_service_pg.c', '/pool.c')) for arg in links[0])

    def build(name, src, expected_links=None):
        dest = work/name
        args = [driver, 'build', src/'main.nx', sdk, dest, *flags]
        if expected_links is None:
            subprocess.run(args, check=True, timeout=60, cwd=work)
        else:
            result = subprocess.run(args, timeout=60, cwd=work, env=trace, capture_output=True, text=True)
            assert result.returncode == 0, result
            check_link(result, expected_links)
        binary = dest/'naxus'
        return binary, inventory(name, binary, (dest/'main.ll').read_text())

    compile_probes(driver, sdk, work)
    catalog, deps = build('catalog', FIXTURES/'catalog')
    assert deps == (False, [], [])
    ddl = output(catalog, cwd=work)
    assert ddl == (work/'migration.sql').read_text()
    assert ddl == 'CREATE TABLE boundary (id integer PRIMARY KEY, note text, tags text[]);'
    print('explicit metadata -> migration.sql -> Files.readText OK')

    # Keep the same import and local variable in the HTTP control and the FFI probe.
    plain = copytree(EXAMPLES/'web', work/'plain-src')
    (plain/'string-ffi.nx').write_text('extern "C" function strlen(s: CStr): CSize;')
    controller = plain/'api-controller.nx'
    controller.write_text("import { strlen } from './string-ffi.nx';\n" + controller.read_text())
    replace(controller, 'health() {', 'health() { let size = 2;')
    _, (pq, calls, linked) = build('plain-web', plain)
    assert not pq and not calls and 'nxpq_run' not in linked
    replace(controller, 'let size = 2;', 'let size = strlen("hi");')
    assert observe(driver, sdk, plain/'main.nx', work/'web-strlen.ll')

    sync = copytree(EXAMPLES/'pg', work/'sync-src')
    replace(sync/'pg-settings.nx', 'host=127.0.0.1 port=5432 ', '')
    app, (pq, _, _) = build('sync', sync)
    assert pq

    direct = copytree(FIXTURES/'direct', work/'direct-src')
    replace(direct/'main.nx', 'host=/private/naxus-test-socket ', '')
    # Exercise the installed CLI and its cache separately from the direct
    # compiler interface. The test must never supply a missing link input.
    unused = copytree(direct, work/'unused-src')
    replace(unused/'main.nx', 'run() {', 'run() { return 0.0; } unused(): double {')
    skipped, deps = build('unused', unused, 0)
    assert deps == (False, [], []) and output(skipped, cwd=work) == ''
    assert '@PQ' not in (work/'unused/main.ll').read_text()
    binary, (pq, calls, linked) = build('direct', direct, 1)
    (direct/'naxus.toml').write_text('name="direct"\nversion="1"\ntype="application"\n')
    for attempt in range(2):
        result = subprocess.run([sdk/'bin/naxus', 'build', '--explain-cache', *flags], cwd=direct,
                                check=True, timeout=60, env=trace, capture_output=True, text=True)
        check_link(result, 1)
        assert 'executable cache miss' in result.stdout, result
        if attempt:
            assert 'IR cache hit' in result.stdout, result
    untraced = dict(os.environ)
    untraced.pop('NAXUS_BOOTSTRAP_TRACE', None)
    hit = output(sdk/'bin/naxus', 'build', '--explain-cache', *flags, cwd=direct, env=untraced)
    assert 'IR cache hit' in hit and 'executable cache miss' in hit, hit
    cli_app = direct/'out'/('release' if release else 'debug')/'direct'
    assert '/libpq.' in output('otool', '-L', cli_app)
    print('SDK and CLI: declared library linked once, no manual flags, IR hit relinked')
    assert pq and set(calls) == {'PQexec', 'PQexecParams', 'PQfinish', 'PQclear', 'PQfreemem'} and not linked

    with PG['cluster'](52486) as (env, sql):
        print('PostgreSQL', sql('SHOW server_version'))
        sql(ddl)
        request_methods(work, build, env, sql)
        run_path(str(ROOT / "scripts/bootstrap/request-io.py"))["verify"](
            work, build, env, sql, replace, PG["eventually"])
        assert output(binary, cwd=work, env=env) == '{日,"a,b","",日}'
        assert sql('SELECT id,note IS NULL,array_to_json(tags) FROM boundary') == '1|t|["日","a,b","","日"]'
        assert sql("SELECT count(*) FROM pg_stat_activity WHERE application_name='nx_direct'") == '0'
        sql('TRUNCATE boundary')
        assert output(cli_app, cwd=direct, env=env) == '{日,"a,b","",日}'
        assert sql('SELECT count(*) FROM boundary WHERE id=1 AND note IS NULL') == '1'
        assert sql("SELECT count(*) FROM pg_stat_activity WHERE application_name='nx_direct'") == '0'
        sql("CREATE TABLE users(id int, name text); INSERT INTO users VALUES (7,'Ada')")
        assert output(app, cwd=work, env=env) == '7\nAda'
        print('sync projection, direct libpq parameters, rollback + commit, UTF-8, NULL, empty element, array text OK')

        projections(work, build, env, sql)

    for workers in (1, 4):
        name = f'web-{workers}'
        web = copytree(EXAMPLES/'web-pg', work/(name+'-src'))
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
            replace(web/'main.nx', 'listen(19085)', f'listen({port})')
            replace(web/'http-config.nx', 'limits(1,', f'limits({workers},')
            server, (pq, _, _) = build(name, web)
            assert pq
        PG['test'](server, port, 52486)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Run without Python -O to enable assertions.')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    parser.add_argument('--release', action='store_true')
    args = parser.parse_args()
    sdk = args.sdk.resolve(strict=True)
    os.environ['NAXUS_SDK'] = str(sdk)
    with TemporaryDirectory() as tmp:
        measure(sdk, Path(tmp).resolve(), args.release)
