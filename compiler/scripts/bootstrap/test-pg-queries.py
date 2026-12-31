"""Compare generated SQL, nominal types and real results on a private PostgreSQL cluster."""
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
SOURCE = Path(__file__).parent / 'fixtures/pg-queries'
DDL = """
CREATE SCHEMA "Order";
CREATE TABLE "Order"."Shelf"(id int PRIMARY KEY, caption text NOT NULL UNIQUE,
    parent int REFERENCES "Order"."Shelf" ON DELETE CASCADE ON UPDATE CASCADE);
CREATE TABLE "Order"."Book"(id serial PRIMARY KEY, label text NOT NULL,
    shelf int NOT NULL REFERENCES "Order"."Shelf" ON DELETE CASCADE ON UPDATE CASCADE,
    notes text, keywords text[], added timestamp(3) NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE UNIQUE INDEX book_code ON "Order"."Book"(shelf,label);
CREATE INDEX labels ON "Order"."Book"(label);
CREATE TABLE "Order"."Credit"(owner int, book int, PRIMARY KEY(owner,book));
CREATE TABLE "Order"."User"(id int PRIMARY KEY, name text NOT NULL, city text NOT NULL);
INSERT INTO "Order"."User" VALUES(1, 'Ada', 'Nara');
CREATE TABLE widths(result text PRIMARY KEY);
CREATE ROLE reader LOGIN;
ALTER ROLE reader SET log_statement = 'all';
GRANT USAGE ON SCHEMA "Order" TO reader;
GRANT SELECT ON ALL TABLES IN SCHEMA "Order" TO reader;
INSERT INTO "Order"."Shelf" VALUES(1,'A',NULL),(2,'B',NULL),(3,'C',4),(4,'D',NULL);
INSERT INTO "Order"."Book"(label,shelf) VALUES('b',3),('a',3),('c',1);
"""
RETURN = ' RETURNING "id", "label", "shelf", "notes", "keywords", "added"'
INSERT = 'INSERT INTO "Order"."Book" ("label", "shelf") VALUES ($1::text, $2::integer)'
CONFLICT = ' ON CONFLICT ("shelf", "label") DO '
CREDIT = ('INSERT INTO "Order"."Credit" ("owner", "book") VALUES ($1::integer, $2::integer)'
          ' ON CONFLICT ("owner", "book") DO NOTHING RETURNING "owner", "book"')
FIND = ('SELECT "b"."label" AS "title", "s"."caption" AS "location", "p"."caption" AS "parent"'
        ' FROM "Order"."Book" AS "b" INNER JOIN "Order"."Shelf" AS "s" ON "b"."shelf" = "s"."id"'
        ' LEFT JOIN "Order"."Shelf" AS "p" ON "s"."parent" = "p"."id"'
        ' WHERE "s"."id" >= $1::integer AND "b"."label" = $2::text')
CASES = {
    'insert': ('INSERT INTO "Order"."Book" ("label", "shelf", "notes", "keywords", "added")'
               ' VALUES ($1::text, $2::integer, $3::text, $4::text[], $5::timestamp(3))' + RETURN),
    'read-key': ('SELECT "id", "label", "shelf", "notes", "keywords", "added" FROM "Order"."Book"'
                 ' WHERE "shelf" = $1::integer AND "label" = $2::text'),
    'batch': 'SELECT "owner", "book" FROM "Order"."Credit" WHERE "owner" = $1::integer AND "book" = $2::integer',
    'widths': '',
    'duplicate': 'duplicate/23505',
    'ignore': INSERT + CONFLICT + 'NOTHING' + RETURN,
    'upsert': INSERT + CONFLICT + 'UPDATE SET "notes" = $3::text' + RETURN,
    'update': ('UPDATE "Order"."Book" SET "notes" = NULL::text, "keywords" = $1::text[]'
               ' WHERE "shelf" = $2::integer AND "label" = $3::text' + RETURN),
    'clear': ('UPDATE "Order"."Book" SET "keywords" = NULL::text[]'
              ' WHERE "shelf" = $1::integer AND "label" = $2::text' + RETURN),
    'undo': 'rolled-back/',
    'remove': 'DELETE FROM "Order"."Book" WHERE "shelf" = $1::integer AND "label" = $2::text' + RETURN,
    'credit': CREDIT, 'again': CREDIT, 'prepare': '',
    'direct': 'SELECT $1::numeric AS price, true AS ok, $2::text[] AS tags',
    'direct-name': 'column/', 'direct-type': 'column/', 'direct-null': 'null/', 'direct-element': 'element/',
    'read-page': ('WITH "__page" AS (SELECT "s".* FROM "Order"."Shelf" AS "s" ORDER BY "s"."caption" DESC,'
                  ' "s"."id" LIMIT $1::bigint OFFSET $2::bigint) SELECT "s"."id" AS "number",'
                  ' "s"."caption" AS "caption", "b"."label" AS "title", "b"."id" AS "bookId"'
                  ' FROM "__page" AS "s" LEFT JOIN "Order"."Book" AS "b" ON "s"."id" = "b"."shelf"'
                  ' ORDER BY "s"."caption" DESC, "s"."id", "b"."label" ASC'),
    'read-find': FIND, 'read-empty': FIND,
    'read-stats': ('SELECT "b"."shelf" AS "shelf", count("b"."id") AS "copies", sum("b"."id") AS "total"'
                   ' FROM "Order"."Book" AS "b" GROUP BY "b"."shelf" HAVING count(*) > $1::bigint'
                   ' ORDER BY "b"."shelf" ASC'),
    'read-count': ('SELECT count("s"."id") AS "occupied" FROM "Order"."Shelf" AS "s"'
                   ' WHERE EXISTS (SELECT 1 FROM "Order"."Book" AS "__match" WHERE "s"."id" = "__match"."shelf")'
                   ' AND "s"."id" > $1::integer'),
}
CONTROLLER = """import { Controller, Post, HttpRequest } from '@naxus/http';
import { Queries } from './queries.nx';
@Controller("/api")
class ApiController {
  constructor(private queries: Queries) {}
  @Post("/check")
  async check(req: HttpRequest) {
    let result = this.queries.check(req.body);
    return Http.ok(result);
  }
}
"""


def compile_app(sdk, flags, root, src, out):
    subprocess.run([sdk/'bin/naxus-compiler', 'build', src, sdk, out, *flags], cwd=root, check=True, timeout=60)
    return root / out / 'naxus'


def generate(sdk, flags, root):
    out = root / 'generated'
    out.mkdir()
    app = compile_app(sdk, flags, root, SOURCE/'main.nx', 'generator')
    subprocess.run([app], cwd=root, check=True, stdout=subprocess.DEVNULL, timeout=15)
    assert 'PQconnect' not in (root/'generator/main.ll').read_text()
    assert not list(out.glob('*-operations.nx'))
    assert not list(out.glob('*-column.nx'))
    assert 'title__null: boolean' in (out/'shelves-row.nx').read_text()
    assert 'bookId__null: boolean' in (out/'shelves-row.nx').read_text()
    assert 'location__null' not in (out/'find-book-row.nx').read_text()
    assert 'total__null: boolean' in (out/'stats-row.nx').read_text()
    assert 'copies: i64' in (out/'stats-row.nx').read_text()
    assert 'total: i64' in (out/'stats-row.nx').read_text()
    assert 'ignore_caption(' in (out/'shelf-query.nx').read_text()
    return out


def triple_page(sdk, flags, root):
    # Keep id unique for the foreign keys, but use all three fields for paging.
    source = (SOURCE/'main.nx').read_text().replace(
        'keys.add(this.schema.key("Shelf", "shelf_pk", "primary", "id", ""));',
        '''columns.add(this.schema.column("Shelf", "aisle", "integer", false, ""));
    keys.add(this.schema.key("Shelf", "shelf_id", "unique", "id", ""));
    keys.add(this.schema.key("Shelf", "shelf_pk", "primary", "id", "caption", "aisle"));''')
    for include in (False, True):
        page = root/('triples' if include else 'partial')
        out = page/'generated'
        out.mkdir(parents=True)
        entry = page/'main.nx'
        field = 'page.add(this.select.field("s", "aisle", "aisle"));' if include else ''
        entry.write_text(source.replace('page.add(this.select.page());', field + 'page.add(this.select.page());'))
        exe = compile_app(sdk, flags, page, entry, 'all' if include else 'missing')
        result = subprocess.run([exe], cwd=page, capture_output=True, timeout=15)
        assert result.returncode == (0 if include else 3), result
        assert (out/'shelves.nx').exists() == include
    query = (out/'shelves.nx').read_text()
    assert query.count('"s"."id", "s"."caption", "s"."aisle"') == 2
    assert 'let key2 = d.cell(start, 4).text;' in query and 'd.cell(i, 4).text != key2' in query
    assert 'select_id__caption__aisle(' in (out/'shelf-query.nx').read_text()
    print('triple parent key required in projection, ordering and row boundaries')


def invalid_plans(sdk, root):
    source = (SOURCE/'main.nx').read_text()
    for i, (old, new, status) in enumerate([
        ('"s", "books", "b", true', '"s", "books", "b", false', 3),
        ('"s", "books", "b", true', '"s", "missing", "b", true', 3),
        ('"s", "books", "b", true', '"s", "books", "s", true', 3),
        ('"s", "id", "number"', '"s", "parent", "number"', 3),
        ('"s", "id", "number"', '"s", "id", "title"', 3),
        ('"b", "label", "title"', '"b", "label", "bad name"', 3),
        ('"s", "caption", "caption"', '"s", "label", "caption"', 3),
        ('"b", "label", "="', '"b", "label", "= x"', 4),
        ('"b", "id", "total"', '"b", "label", "total"', 5),
        ('"b", "shelf", false', '"b", "label", false', 5),
        ('"price", "numeric"', '"price", "unsupported"', 7),
    ]):
        work = root/f'invalid{i}'
        (work/'generated').mkdir(parents=True)
        assert old in source
        (work/'main.nx').write_text(source.replace(old, new))
        gen = compile_app(sdk, [], work, work/'main.nx', 'program')
        result = subprocess.run([gen], cwd=work, text=True, capture_output=True, timeout=15)
        assert result.returncode == status, (new, result)
        name = {3: 'shelves', 4: 'find-book', 5: 'stats', 7: 'offer'}[status]
        assert not (work/'generated'/f'{name}.nx').exists()
    print('11 invalid declarations rejected before query output', flush=True)


def check_types(sdk, root, entry, fixture, program):
    for old, new, reason in [
        ('ignore_owner__book', 'ignore_owner', 'unresolved method'),
        ('ignore_owner__book', 'ignore_book', 'unresolved method'),
        ('ignore_shelf__label', 'ignore_label', 'unresolved method'),
        ('upsert_shelf__label', 'upsert_shelf', 'unresolved method'),
        ('ignore_shelf__label', 'ignore_notes', 'unresolved method'),
        ('ignore_owner__book(d, credit)', 'ignore_owner__book(d, row)', 'BookInsert'),
        ('bind(d, 1, label)', 'bind(d, label, 1)', 'String'),
        ('bind(d, 2, 1)', 'bind(d, 2)', 'no matching overload'),
        ('.read(d, i).caption', '.read(d, i).shelf', 'unknown field'),
        ('found.location != "C"', 'found.location__null', 'unknown field'),
        ('group.copies != 2', 'group.copies__null', 'unknown field'),
    ]:
        assert old in program
        fixture.write_text(program.replace(old, new))
        result = subprocess.run([sdk/'bin/naxus-compiler', 'compile', entry, sdk/'packages', 'bad.ll'],
                                cwd=root, text=True, capture_output=True, timeout=30)
        assert result.returncode == 1 and reason in result.stdout + result.stderr, (new, result)
        assert not (root/'bad.ll').exists()
        print('rejected', new, reason)
    fixture.write_text(program)


def web_source(src, workers, port):
    copytree(ROOT/'examples/web', src)
    (src/'api-controller.nx').write_text(CONTROLLER)
    for file, old, new in [('main', 'listen(19084)', f'listen({port})'),
                           ('http-config', 'limits(4,', f'limits({workers},')]:
        path = src / (file + '.nx')
        assert old in path.read_text()
        path.write_text(path.read_text().replace(old, new))


def build(sdk, flags, root, generated, workers, port):
    src = root/'src'
    code = (SOURCE/'queries.nx').read_text().replace('host=/private/naxus-test-socket ', '')
    if workers:
        web_source(src, workers, port)
        code = code.replace('PgSync', 'PgAsync').replace('orm/pg-sync', 'orm/async/pg-async')
        code = code.replace('run(d, schema, rollback)', 'run(d, schema, rollback, 2, 2, 2000, 2000)')
    else:
        src.mkdir()
        (src/'main.nx').write_text("""import { Queries } from './queries.nx';
class App {
  constructor(private queries: Queries) {}
  run() {
""" + ''.join(f'    console.log(this.queries.check("{key}"));\n' for key in CASES) +
            '    return 0.0;\n  }\n}\n')
    copytree(generated, src/'generated')
    fixture = src/'queries.nx'
    fixture.write_text(code)
    app = compile_app(sdk, flags, root, src/'main.nx', 'out')
    ir = (root/'out/main.ll').read_text()
    for symbol in ('PQsendPrepare', 'PQsendQueryPrepared', 'PQclear', 'PQfinish'):
        assert '@' + symbol + '(' in ir
    for symbol in ('nxpq_run', 'nx_app_select', 'nx_app_begin', 'PgSchema', 'PgQueries', 'PgShape'):
        assert symbol not in ir
    if not workers:
        check_types(sdk, root, src/'main.nx', fixture, code)
        # Trigger the guard before a connection can be acquired. A missing guard
        # returns "unexpected" and leaves the probe with a zero exit status.
        entry = src/'main.nx'
        setup = entry.read_text().split('    console.log(')[0]
        for key in ('too-many', 'empty-update', 'bad-mode'):
            entry.write_text(setup + f'    console.log(this.queries.check("{key}"));\n    return 0.0;\n  }}\n}}\n')
            probe = compile_app(sdk, flags, root, entry, key)
            result = subprocess.run([probe], cwd=root, capture_output=True, text=True, timeout=5)
            assert result.returncode > 0 and 'unhandled error' in result.stderr + result.stdout, result
        print('parameter limit, empty update and invalid returning mode rejected before connection', flush=True)
    return app


def http(app, root, env, sql, port, scenario=None):
    server = subprocess.Popen([app], env=env, cwd=root)
    try:
        def send(key):
            conn = HTTPConnection('127.0.0.1', port, timeout=6)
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
        if scenario:
            scenario(send)
            return
        for key, want in CASES.items():
            got = send(key)
            assert got == want, (key, got, want)
        sql('GRANT UPDATE(id) ON "Order"."Book" TO reader')
        assert send('read-count') == 'denied/'
        sql('REVOKE UPDATE(id) ON "Order"."Book" FROM reader')
        assert send('read-count') == CASES['read-count']
    finally:
        server.terminate()
        server.wait(timeout=5)


def request_batches(sdk, flags, root, env, sql, generated):
    """One nonblocking batch per request, with two SELECTs around a write."""
    log = Path(env['PGHOST'])/'server.log'
    active = "SELECT count(*) FROM pg_stat_activity WHERE application_name='scoped_batch'"
    current = """SELECT name FROM "Order"."User" WHERE id=1"""

    def exercise(send):
        previous = None
        for key, want, saved in [('Lin', 'Ada/Nara/Lin', 'Lin'), ('undo', 'rolled-back', 'Lin'),
                                 ('fail', 'failed', 'Lin'), ("o'h", "Lin/Nara/o'h", "o'h"),
                                 ('cancel', 'cancelled', "o'h"), ('Ada', "o'h/Nara/Ada", 'Ada')]:
            offset = log.stat().st_size
            answer = send(key)
            assert answer == want, (key, answer, want)
            if key in ('fail', 'cancel'):
                PG['eventually'](lambda: sql(active) == '0')
            else:
                assert sql(active) == '1'
            assert sql(current) == saved
            trace = [line for line in log.read_bytes()[offset:].decode().splitlines()
                     if ' scoped_batch ' in line]
            pids = {line.split()[0] for line in trace}
            assert len(pids) == 1, trace
            pid = pids.pop()
            if previous is not None:
                assert pid == previous, (previous, pid, trace)
            assert sum('BEGIN;' in line for line in trace) == 1, trace
            commands = [line.split('execute <unnamed>: ')[1] for line in trace
                        if 'execute <unnamed>: ' in line and '"Order"."User"' in line]
            assert commands[0].startswith('SELECT ') and commands[1].startswith('UPDATE '), trace
            if key in ('fail', 'cancel'):
                assert len(commands) == 2 and not any('COMMIT' in line for line in trace), trace
                previous = None
            else:
                assert len(commands) == 3 and commands[2] == commands[0], trace
                finish = 'ROLLBACK' if key == 'undo' else 'COMMIT'
                assert sum(finish in line for line in trace) == 1, trace
                assert sum('DISCARD ALL' in line for line in trace) == 1, trace
                previous = pid

    for workers in (1, 4):
        work = root/f'batch-{workers}'
        src = work/'src'
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1', 0))
            port = reserve.getsockname()[1]
            web_source(src, workers, port)
            copytree(generated, src/'generated')
            (src/'queries.nx').write_text((SOURCE/'request.nx').read_text())
            batch = (SOURCE/'user-batch.nx').read_text()
            (src/'user-batch.nx').write_text(batch.replace('host=/private/naxus-test-socket ', ''))
            app = compile_app(sdk, flags, work, src/'main.nx', 'out')
        ir = (work/'out/main.ll').read_text()
        assert '@nx_web_wait_io(' in ir and '@PQsendQueryPrepared(' in ir
        assert all(name not in ir for name in ('@nx_app_select', '@nxpq_', '@nx_app_begin'))
        http(app, work, env, sql, port, exercise)
        PG['eventually'](lambda: sql(active) == '0')
        print('workers', workers, 'scoped HTTP batch, transaction, failure, cancellation and reuse OK', flush=True)


def renamed_fields(sdk, flags, root, source):
    # Renaming User.city to town could otherwise overwrite the descriptor
    # of another table named UserTown. Compile both names from the same output.
    work = root/'renamed-fields'
    out = work/'generated'
    out.mkdir(parents=True)
    generator = work/'main.nx'
    source = source.replace('"city"', '"town"')
    source = source.replace('    keys.add(this.schema.key("User",', '''
    columns.add(this.schema.column("UserTown", "id", "integer", false, ""));
    keys.add(this.schema.key("User",''')
    generator.write_text(source)
    exe = compile_app(sdk, flags, work, generator, 'plans')
    subprocess.run([exe], cwd=work, check=True, timeout=15, stdout=subprocess.DEVNULL)
    assert not (out/'user-city-column.nx').exists()
    assert 'struct UserTownColumn<' in (out/'user-town-column.nx').read_text()
    assert 'struct User_townColumn ' in (out/'user_town-column.nx').read_text()
    assert 'town: string;' in (out/'city-row.nx').read_text()
    generator.write_text("""import { Tables } from './tables.nx';
class App {
  run() { console.log(Tables.users.town.key, Tables.towns.id.key); return 0.0; }
}""")
    (work/'tables.nx').write_text("""import { UserSchema } from './generated/user-schema.nx';
import { UserTownSchema } from './generated/user-town-schema.nx';
namespace Tables {
  const users = UserSchema.table("User", { town: UserSchema.field_town() });
  const towns = UserTownSchema.table("UserTown", { id: UserTownSchema.field_id() });
}""")
    app = compile_app(sdk, flags, work, generator, 'names')
    assert subprocess.check_output([app], cwd=work, text=True, timeout=10) == 'town\nid\n'
    print('regenerated column and conflicting table name OK')


def scoped(sdk, flags, root, env, sql):
    """Exercise the generated transaction services without the application SQL path."""
    work = root/'scoped'
    out = work/'generated'
    out.mkdir(parents=True)
    source = (SOURCE/'main.nx').read_text().splitlines()
    # Use the exact schema and query declarations from the standalone batch suite.
    generator = work/'main.nx'
    generator.write_text('\n'.join(
        line.replace('"generated")', '"generated", true)')
        if 'this.queries.emit(' in line or 'this.select.emit(' in line else line for line in source))
    renamed_fields(sdk, flags, root, generator.read_text())
    program = compile_app(sdk, flags, work, generator, 'plans')
    subprocess.run([program], cwd=work, check=True, timeout=15, stdout=subprocess.DEVNULL)
    assert 'PQconnect' not in (work/'plans/main.ll').read_text()
    assert {p.stem for p in out.glob('*-operations.nx')} == {
        name + '-operations' for name in ('book-query', 'shelf-query', 'credit-query', 'user-query',
                                           'shelves', 'find-book', 'stats', 'occupied', 'user', 'city')}
    columns = {'book': 'id label shelf notes keywords added', 'shelf': 'id caption parent',
               'credit': 'owner book', 'user': 'id name city'}
    expected = {table + '-column' for table in columns}
    expected.update(f'{table}-{key}-column' for table, names in columns.items() for key in names.split())
    assert {p.stem for p in out.glob('*-column.nx')} == expected
    assert {p.stem for p in out.glob('*-selection.nx')} == {'user-selection', 'city-selection'}
    main = (SOURCE/'transaction.nx').read_text().replace('host=/private/naxus-test-socket ', '')
    generator.write_text(main)

    def transaction(calls, *, reader=False, rollback=False):
        prefix = main[:main.index('        console.log(t.resolve<Operations>().read());')]
        if reader:
            prefix = prefix.replace('user=postgres application_name=generated37", ""',
                                    'user=reader application_name=generated37", "Order"')
        undo = 'true' if rollback else 'false'
        generator.write_text(prefix + '        ' + calls + '\n' +
                             '        console.log(t.resolve<PgSession>().finish(lease, ' + undo + '));\n'
                             '      }\n    });\n    return 0.0;\n  }\n}\n')

    service = work/'operations.nx'
    code = (SOURCE/'operations.nx').read_text()
    service.write_text(code)
    for file in ('tables.nx', 'pg.nx', 'pg-query.nx'):
        (work/file).write_text((SOURCE/file).read_text())
    app = compile_app(sdk, flags, work, generator, 'client')
    ir = (work/'client/main.ll').read_text()
    assert '@nx_resource_take(' in ir and '@nx_resource_store(' in ir
    assert all(name not in ir for name in ('@nx_app_select', '@nxpq_', '@nx_app_begin'))
    sql("ALTER SYSTEM SET log_line_prefix = '%p %x %a '")
    sql('SELECT pg_reload_conf()')
    PG['eventually'](lambda: sql('SHOW log_line_prefix') == '%p %x %a')
    sql("ALTER ROLE postgres SET log_statement = 'all'")
    log = Path(env['PGHOST'])/'server.log'

    def execute(binary, expected):
        offset = log.stat().st_size
        p = subprocess.run([binary], cwd=work, env=env, timeout=15, text=True, capture_output=True)
        assert p.returncode == expected, (p.returncode, p.stdout, p.stderr)
        PG['eventually'](lambda: sql("SELECT count(*) FROM pg_stat_activity WHERE application_name='generated37'") == '0')
        traces = [line for line in log.read_bytes()[offset:].decode().splitlines() if ' generated37 ' in line]
        assert len({line.split()[0] for line in traces}) == 1, traces
        return p.stdout.splitlines(), traces

    lines, trace = execute(app, 0)
    assert lines == ['bCD', 'Ada Nara Lin', '0', '2', '3', '0', 'B', 'revised', 'revised', 'a,b', 'NULL', '0', '0',
                     'a,b', 'committed', 'NULL'], lines
    commands = [line for line in trace if 'execute <unnamed>:' in line]
    assert sum('BEGIN;' in line for line in trace) == 1, trace
    assert sum('COMMIT' in line for line in trace) == 1, trace
    assert sum('DISCARD ALL' in line for line in trace) == 1, trace
    assert sum('ON CONFLICT' in line for line in commands) == 3, commands
    assert all("a'b" not in line for line in commands)
    writes = [line for line in commands if 'INSERT INTO' in line or 'UPDATE ' in line or 'DELETE FROM' in line]
    assert len(writes) == 7, writes
    assert sum('FROM "Order"."User"' in line for line in commands) == 2, commands
    tx = {line.split()[1] for line in commands if line.split()[1] != '0'}
    assert len(tx) == 1, commands
    assert sql("""WITH deleted AS (DELETE FROM "Order"."Book" WHERE shelf=2 RETURNING label)
                  SELECT label FROM deleted""") == "a'b 雨"

    transaction('console.log(t.resolve<Operations>().read());', reader=True)
    reader = compile_app(sdk, flags, work, generator, 'reader')
    assert execute(reader, 0)[0] == ['bCD', 'committed']
    sql('GRANT UPDATE(id) ON "Order"."Book" TO reader')
    denied, traces = execute(reader, 0)
    assert denied == ['denied'] and not any(CASES['read-page'] in line for line in traces)
    sql('REVOKE UPDATE(id) ON "Order"."Book" FROM reader')
    assert execute(reader, 0)[0] == ['bCD', 'committed']
    # Keep the SQL valid while mismatching the operation's claimed schema.
    page = out/'shelves.nx'
    saved = page.read_text()
    page.write_text(saved.replace("return 'Order';", "return 'other';"))
    wrong = compile_app(sdk, flags, work, generator, 'schema')
    assert not any(CASES['read-page'] in line for line in execute(wrong, 1)[1])
    page.write_text(saved)

    # Both the expression child and the generated service are normal methods.
    child = work/'pg-query.nx'
    original = child.read_text()
    user = out/'user-operations.nx'
    definition = user.read_text()
    renamed = original.replace('many():', 'collect():').replace('this.selected.many()', 'this.selected.fetch()')
    child.write_text(renamed)
    user.write_text(definition.replace('many():', 'fetch():'))
    call = 'select(users.id, users.name).many()'
    caller = code.replace(call, 'select(users.id, users.name).collect()')
    assert caller.count('.collect()') == 2
    service.write_text(caller)
    transaction('t.resolve<Operations>().names();', rollback=True)
    sql("""UPDATE "Order"."User" SET name='Ada'""")
    changed, trace = execute(compile_app(sdk, flags, work, generator, 'renamed'), 0)
    assert changed == ['Ada Nara Lin', 'rolled-back'], changed
    assert sql("""SELECT name FROM "Order"."User" WHERE id=1""") == 'Ada'
    # Same type and ordinal, different table. Reject before producing IR.
    other = caller.replace('let users = Tables.users;', 'let users = Tables.users; let books = Tables.books;')
    for file, replacement, reason in [
        (user, definition[:definition.index('  many(')] + '}\n', 'unresolved method'),
        (child, renamed[:renamed.index('  collect(')] + '}\n', 'unresolved method'),
        (service, caller.replace('users.id, users.name', 'users.name, users.id'), 'mapped field type mismatch'),
        (service, caller.replace('users.id, users.name', 'users.id, users.missing'), 'unknown mapped field'),
        (service, other.replace('users.id, users.name', 'users.id, books.label'), 'descriptor type mismatch'),
        (service, other.replace('users.id, users.name', 'books.id, users.name'), 'descriptor type mismatch'),
        (service, caller.replace('before[0].name', 'before[0].city'), 'unknown field'),
    ]:
        current = file.read_text()
        assert current != replacement
        file.write_text(replacement)
        invalid = subprocess.run([sdk/'bin/naxus-compiler', 'compile', generator, sdk/'packages', 'bad.ll'],
                                 cwd=work, text=True, capture_output=True, timeout=30)
        assert invalid.returncode == 1 and reason in invalid.stdout + invalid.stderr, (reason, invalid)
        assert not (work/'bad.ll').exists()
        file.write_text(current)
    child.write_text(original)
    user.write_text(definition)
    # A different string column of this table still satisfies the parameter
    # type. The declared projection must refuse it before sending a query.
    service.write_text(code.replace('users.id, users.name', 'users.id, users.city'))
    wrong = compile_app(sdk, flags, work, generator, 'wrong-projection')
    _, traces = execute(wrong, 1)
    assert not any('FROM "Order"."User"' in line for line in traces), traces

    # The SQL and its server-side result are valid. Only the generated decoder
    # is wrong. Reject the empty projection and discard the earlier write.
    transaction('let rows = t.resolve<Operations>().write("missing");')
    service.write_text(code.replace('let empty = this.find.many(1, label);',
        'let prior = this.books.insert(this.writes.createInsert("prior", 2));\n'
        '    console.log(prior[0].label);\n    let empty = this.find.many(1, label);'))
    decoder = out/'find-book.nx'
    good = decoder.read_text()
    check = "d.checkColumn(0, 'title', 25, false)"
    assert check in good
    for name, bad in [('order', "'location', 25, false"), ('oid', "'title', 23, false"),
                      ('null', "'title', 25, true")]:
        decoder.write_text(good.replace(check, 'd.checkColumn(0, ' + bad + ')'))
        invalid = compile_app(sdk, flags, work, generator, 'bad-' + name)
        failed, log_lines = execute(invalid, 1)
        assert failed[:1] == ['prior'], (name, failed)
        assert sum('execute <unnamed>: INSERT INTO' in line for line in log_lines) == 1, log_lines
        assert any(CASES['read-empty'] in line for line in log_lines), log_lines
        assert not any('COMMIT' in line for line in log_lines)
        assert sql("""SELECT count(*) FROM "Order"."Book" WHERE shelf=2""") == '0'
    decoder.write_text(good)
    print('scoped projections, typed operations, ownership, empty mismatches and rollback OK')
    transaction('console.log(t.resolve<Operations>().read());')
    typed_projections(sdk, flags, work, generator, execute)
    declared_projections(sdk, flags, work/'declared', generator, execute)
    request_batches(sdk, flags, root, env, sql, out)


def typed_projections(sdk, flags, work, generator, execute):
    for name in ('operations', 'pg', 'tables'):
        (work/f'{name}.nx').write_text((SOURCE/f'typed-{name}.nx').read_text())
    service = work/'operations.nx'
    tables = work/'tables.nx'
    app = compile_app(sdk, flags, work, generator, 'typed')
    ir = (work/'typed/main.ll').read_text()
    assert all(name not in ir for name in ('@nx_app_select', '@nxpq_', '@nx_app_begin'))
    result, trace = execute(app, 0)
    assert result == ['Ada Nara Ada Nara', 'committed'], result
    assert sum('BEGIN;' in line for line in trace) == 1, trace
    assert sum('COMMIT' in line for line in trace) == 1, trace
    assert sum('DISCARD ALL' in line for line in trace) == 1, trace
    selects = [line.split('execute <unnamed>: ')[1] for line in trace if 'execute <unnamed>: SELECT ' in line]
    assert selects == [
        'SELECT "u"."id" AS "id", "u"."name" AS "name" FROM "Order"."User" AS "u" ORDER BY "u"."id" ASC',
        'SELECT "u"."id" AS "id", "u"."city" AS "city" FROM "Order"."User" AS "u"',
    ] * 2, selects
    city = work/'generated/city-selection.nx'
    reject_projections(sdk, work, generator, [
        (service, 'List<CityRow>', 'List<UserRow>', 'expected List:UserRow, got List:CityRow'),
        (service, 'cities[0].city', 'cities[0].name', 'unknown field'),
        (service, 'users.id, users.city', 'users.city, users.id', 'mapped field type mismatch'),
        (service, 'users.id, users.city', 'users.id, Tables.books.label', 'descriptor type mismatch'),
        (tables, 'city: UserSchema.field_city()', 'city: UserSchema.field_name()', 'descriptor layout mismatch'),
        (city, 'many():', 'removed():', 'unresolved method'),
    ])
    print('distinct mapped columns, inferred and explicit rows in one transaction OK')


def declared_projections(sdk, flags, work, transaction, execute):
    """Build the user's Pg and Tables in Naxus without copying the two hand-written examples."""
    out = work/'generated'
    out.mkdir(parents=True)
    main = work/'main.nx'
    main.write_text((SOURCE/'declared-generator.nx').read_text())
    plans = compile_app(sdk, flags, work, main, 'plans')
    subprocess.run([plans], cwd=work, check=True, timeout=15, stdout=subprocess.DEVNULL)
    assert 'PQconnect' not in (work/'plans/main.ll').read_text()
    assert (out/'pg.nx').read_text().count('  select(') == 6
    assert {p.stem for p in out.glob('*-selection.nx')} == {
        name + '-selection' for name in ('user', 'city', 'place', 'forward', 'reverse', 'detail')}
    service = work/'operations.nx'
    service.write_text((SOURCE/'declared-operations.nx').read_text())
    main.write_text(transaction.read_text())
    app = compile_app(sdk, flags, work, main, 'client')
    ir = (work/'client/main.ll').read_text()
    assert '@nx_resource_take(' in ir and '@nx_resource_store(' in ir
    assert all(name not in ir for name in ('@nx_app_select', '@nxpq_', '@nx_app_begin'))
    result, trace = execute(app, 0)
    assert result == ['Ada Nara Nara Ada/Nara Nara/Ada Nara/Ada', 'committed'], result
    for statement in ('BEGIN;', 'COMMIT', 'DISCARD ALL'):
        assert sum(statement in line for line in trace) == 1, trace
    prefix = 'execute <unnamed>: SELECT '
    selects = [line.split(prefix)[1] for line in trace if prefix in line]
    assert selects == [
        ', '.join(f'"u"."{col}" AS "{col}"' for col in order.split()) + ' FROM "Order"."User" AS "u"'
        for order in ('id name', 'id city', 'city', 'name city', 'city name', 'city id name')
    ], selects
    reject_projections(sdk, work, main, [
        (service, 'List<ReverseRow>', 'List<ForwardRow>', 'expected List:ForwardRow, got List:ReverseRow'),
        (service, 'users.city, users.id, users.name', 'users.id, users.name, users.city', 'mapped field type mismatch'),
        (service, 'users.id, users.name', 'users.name, users.name', 'mapped field type mismatch'),
        (service, 'single[0].city', 'single[0].name', 'unknown field'),
    ])
    print('generated Pg and Tables, six projections and exact SQL order in one transaction OK')


def reject_projections(sdk, work, generator, changes):
    for file, old, new, diagnostic in changes:
        before = file.read_text()
        assert old in before
        file.write_text(before.replace(old, new))
        bad = subprocess.run([sdk/'bin/naxus-compiler', 'compile', generator, sdk/'packages', 'typed-bad.ll'],
                             cwd=work, text=True, capture_output=True, timeout=30)
        assert bad.returncode == 1 and diagnostic in bad.stdout + bad.stderr, (diagnostic, bad)
        assert not (work/'typed-bad.ll').exists()
        file.write_text(before)


def verify(sdk, flags, root):
    generated = generate(sdk, flags, root)
    triple_page(sdk, flags, root)
    if not flags:
        invalid_plans(sdk, root)
    with PG['cluster'](int(os.environ.get('NAXUS_TEST_PG_PORT', '52544'))) as (env, sql):
        sql(DDL)
        log = Path(env['PGHOST'])/'server.log'
        print('queries', sql('SHOW server_version'), flags, flush=True)
        for workers in (0, 1, 4):
            work = root/str(workers)
            work.mkdir()
            sql('TRUNCATE "Order"."Credit", widths')
            with socket.socket() as reserve:
                reserve.bind(('127.0.0.1', 0))
                port = reserve.getsockname()[1]
                app = build(sdk, flags, work, generated, workers, port)
            if workers:
                http(app, work, env, sql, port)
            else:
                lines = subprocess.check_output([app], env=env, cwd=work, text=True, timeout=20).splitlines()
                assert len(lines) == len(CASES), lines
                for key, got in zip(CASES, lines):
                    assert got == CASES[key], (key, got, CASES[key])
            PG['eventually'](lambda: sql("SELECT count(*) FROM pg_stat_activity WHERE application_name='nx_queries'") == '0')
            assert sql('SELECT * FROM "Order"."Credit" ORDER BY owner,book') == '1|6\n1|7\n3|5\n5|8'
            assert sql('SELECT count(*) FROM "Order"."Book"') == '3'
            expected_widths = [''.join(str(j) for j in range(1, n+1)) for n in range(11)]
            assert sql("SELECT string_agg(result, ',' ORDER BY length(result)) FROM widths") == ','.join(expected_widths)
            # Each mode must execute exactly one page statement, even with multiple children.
            expected = (0, 1, 4).index(workers) + 1
            statements = log.read_text()
            assert statements.count('execute <unnamed>: ' + CASES['read-page']) == expected
            # One application statement per successful read. The checkout policy
            # query and transaction setup are counted separately.
            executed = [line.split('execute <unnamed>: ')[1] for line in statements.splitlines()
                        if 'execute <unnamed>: ' in line and '"Order".' in line]
            reads = [v for k, v in CASES.items() if k.startswith('read-')]
            assert executed == reads + (reads + [CASES['read-count']]) * (expected - 1), executed
            print('workers', workers, len(CASES), 'query cases, one page SQL, two parents, three rows, release OK', flush=True)
        scoped(sdk, flags, root, env, sql)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('requires assertions')
    sdk = Path(sys.argv[1]).resolve(strict=True)
    os.environ['NAXUS_SDK'] = str(sdk)
    with TemporaryDirectory() as tmp:
        verify(sdk, sys.argv[2:], Path(tmp).resolve())
