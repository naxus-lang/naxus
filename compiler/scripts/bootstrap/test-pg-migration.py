"""Exercise the SDK diff library only on disposable PostgreSQL databases."""
import hashlib
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / 'fixtures/pg-migration/main.nx'
cluster = run_path(str(HERE.parent / 'test-web-pg.py'))['cluster']
LIVE = 'dbname=postgres user=observer'
SHADOW = 'dbname=naxus_shadow_diff user=replay'
SCHEMA = 'CREATE SCHEMA library; '
TABLE = SCHEMA + 'CREATE TABLE library."Shelf" (title text NOT NULL);'
GRANT = 'GRANT USAGE ON SCHEMA library TO observer; GRANT SELECT ON ALL TABLES IN SCHEMA library TO observer;'


def digest(sql):
    return hashlib.sha256(sql.encode()).hexdigest()


def build(sdk, root, source, release):
    root.mkdir()
    entry = root / 'main.nx'
    entry.write_text(source)
    cmd = [sdk/'bin/naxus-compiler', 'build', entry, sdk, 'test']
    subprocess.run(cmd + (['--release'] if release else []), cwd=root, check=True)
    ir = (root/'test/main.ll').read_text()
    assert '@PQexecParams(' in ir and '@PQexec(' in ir and '@nxpq_open(' not in ir
    assert '@nx_app_select(' not in ir
    return root/'test/naxus'


def databases(sql):
    sql('CREATE ROLE observer LOGIN; CREATE ROLE replay LOGIN; CREATE ROLE writer LOGIN')
    sql('CREATE DATABASE naxus_shadow_diff OWNER replay')
    sql('CREATE DATABASE ordinary OWNER replay')


def shadow_sql(env, query):
    return subprocess.check_output(['psql', '-XAt', '-v', 'ON_ERROR_STOP=1', '-d', 'naxus_shadow_diff',
                                    '-c', query], env=env, text=True).strip()


class Cases:
    def __init__(self, exe, env, sql):
        self.exe, self.env, self.sql = exe, env, sql
        self.n = 0

    def reset(self, history='', extra=''):
        self.sql('SET client_min_messages=warning; DROP SCHEMA IF EXISTS library CASCADE;')
        if history:
            self.sql(history + GRANT + extra)

    def run(self, mode, history=(), status='ok', matches=(), approve=(), **options):
        self.n += 1
        root = self.exe.parent.parent / str(self.n)
        root.mkdir()
        inputs = dict(mode=mode, count=str(len(history)), version='v2', parent='v1', file='v2',
                      live=LIVE, shadow=SHADOW, first='', second='', third='')
        for i, ddl in enumerate(history, 1):
            inputs[f'v{i}.sql'] = ddl
            inputs[f'pin{i}'] = digest(ddl)
        inputs.update(zip(['first', 'second', 'third'], approve))
        inputs.update(options)
        for name, value in inputs.items():
            (root/name).write_text(value)
        p = subprocess.run([self.exe], env=self.env, cwd=root, text=True, capture_output=True, timeout=20)
        output = p.stdout.splitlines()
        assert p.returncode == 0 and output and output[0] == status, (self.n, mode, status, p)
        for message in matches:
            assert message in p.stdout, (self.n, message, output)
        sql = (root/'candidate.sql').read_text()
        if status != 'ok':
            assert sql == '', (self.n, sql)
        else:
            assert sql.splitlines() == [s.removeprefix('candidate ') for s in output if s.startswith('candidate ')]
        return sql, output[1:]


def verify(c):
    run = c.run
    sql = c.sql
    c.reset()
    run('invalid', status='invalid column')
    run('simple', status='denied', live='dbname=postgres user=postgres')
    run('simple', status='shadow-denied', shadow=LIVE)
    run('simple', status='shadow-denied', shadow='dbname=ordinary user=replay')
    run('simple', [''], 'history-empty')
    run('simple', status='shadow-denied', shadow='dbname=postgres user=replay')
    run('simple', status='shadow-denied', live='dbname=naxus_shadow_diff user=observer')
    run('simple', status='shadow-denied', shadow='dbname=naxus_shadow_diff user=postgres')
    run('simple', status='shadow-denied', shadow='dbname=naxus_shadow_diff user=observer')
    run('simple', [TABLE, 'SELECT 1'], 'history-parent', parent='other')
    run('simple', [TABLE, 'SELECT 1'], 'history-version', file='other')
    run('simple', [TABLE, 'SELECT 1'], 'history-duplicate', version='v1', file='v1')
    run('missing', [TABLE, 'SELECT 1'], 'history-length')
    run('simple', ['bad SQL', 'edited'], 'history-checksum', pin2=digest('original'))
    run('simple', [TABLE, 'bad SQL'], 'history-replay')
    assert shadow_sql(c.env, "SELECT to_regnamespace('library') IS NULL") == 't'
    shadow_sql(c.env, 'CREATE SCHEMA occupied')
    run('simple', [TABLE], 'shadow-denied')
    shadow_sql(c.env, 'DROP SCHEMA occupied')
    print('invalid declaration, roles, same DB aliases, nonempty shadow, history chain, checksum and rollback OK')

    public, _ = run('public')
    assert 'CREATE SCHEMA' not in public and 'CREATE TABLE "public"."Shelf"' in public
    sql(public + ' GRANT SELECT ON public."Shelf" TO observer;')
    assert run('public', ['-- 既定の名前空間\n'+public]) == ('', [])
    sql('DROP TABLE public."Shelf"')

    create, _ = run('cycle')
    assert create == run('cycle')[0]
    assert create.startswith('CREATE SCHEMA "library";')
    assert create.count('FOREIGN KEY') == 2
    assert create.rindex('ADD COLUMN') < create.index('PRIMARY KEY') < create.index('UNIQUE INDEX')
    assert create.index('UNIQUE INDEX') < create.index('CREATE INDEX') < create.index('FOREIGN KEY')
    sql(create + GRANT)
    assert run('cycle', [create]) == ('', [])
    assert sql("""SELECT count(*) FROM pg_constraint WHERE contype='f' AND connamespace='library'::regnamespace
                  AND confupdtype='c' AND confdeltype='c'""") == '2'
    assert sql("""SELECT pg_get_serial_sequence('library."Book"','id') IS NOT NULL""") == 't'
    print('repeatable SQL, cyclic references, serial ownership, ordered composite keys, re-diff zero OK')

    # A changed existing foreign key must be checked against live rows.
    lines = create.splitlines(keepends=True)
    without_fk = ''.join(s for s in lines if 'book_fk' not in s)
    fk = next(s.strip() for s in lines if 'book_fk' in s)
    c.reset(without_fk, """INSERT INTO library."Book" (code,shelf) VALUES('a',1)""")
    run('cycle', [without_fk], 'unsafe', ['unsafe orphan'], [fk])
    sql('INSERT INTO library."Shelf"(id) VALUES (1)')
    run('cycle', [without_fk], 'review', ['checked orphan'])
    assert run('cycle', [without_fk], approve=[fk])[0].strip() == fk
    sql(fk)
    assert run('cycle', [without_fk, fk]) == ('', [])
    # When a key is replaced, inbound references must be removed first.
    replacement = create.replace('CONSTRAINT "shelf_pk" PRIMARY KEY ("id")',
        'CONSTRAINT "shelf_pk" PRIMARY KEY ("id", "book")').replace(
        'ALTER TABLE "library"."Book" ADD CONSTRAINT "book_fk"',
        'CREATE UNIQUE INDEX "prior_id" ON "library"."Shelf" ("id"); ALTER TABLE "library"."Book" ADD CONSTRAINT "book_fk"')
    c.reset(replacement)
    _, messages = run('cycle', [replacement], 'review')
    approvals = [m.removeprefix('review ') for m in messages if m.startswith('review ')]
    change, _ = run('cycle', [replacement], approve=approvals)
    assert change.index('DROP CONSTRAINT "book_fk"') < change.index('DROP INDEX') < change.index('DROP CONSTRAINT "shelf_pk"')
    assert change.index('PRIMARY KEY') < change.index('ADD CONSTRAINT "book_fk"')
    sql(change)
    assert run('cycle', [replacement, change]) == ('', [])
    print('public namespace, UTF-8 history, existing orphans and dependent foreign key rebuild OK')

    # Removing old nodes never synthesizes a rename, even on empty data.
    c.reset(SCHEMA + 'CREATE TABLE library."Old"(title text NOT NULL);')
    run('simple', [SCHEMA + 'CREATE TABLE library."Old"(title text NOT NULL);'], 'manual', ['possible-rename table Old'])
    old = SCHEMA + 'CREATE TABLE library."Shelf"(label text NOT NULL);'
    c.reset(old)
    _, report = run('simple', [old], 'manual', ['possible-rename column Shelf.label'])
    assert not any('DROP' in s or 'ADD COLUMN' in s for s in report)
    renamed = TABLE + ' CREATE UNIQUE INDEX old_name ON library."Shelf"(title);'
    c.reset(renamed)
    run('unique', [renamed], 'manual', ['possible-rename unique Shelf.old_name'])
    c.reset(TABLE, 'ALTER TABLE library."Shelf" ADD COLUMN accidental text;')
    _, report = run('extend', [TABLE], 'drift', ['drift extra column Shelf.accidental', 'candidate ALTER TABLE'])
    assert not any('DROP' in s for s in report)
    sql('ALTER TABLE library."Shelf" DROP COLUMN accidental;')
    add, _ = run('extend', [TABLE])
    assert add == 'ALTER TABLE "library"."Shelf" ADD COLUMN "note" text;\n'
    sql(add)
    assert run('extend', [TABLE, add]) == ('', [])
    run('extend', [TABLE], 'drift', ['drift extra column Shelf.note', 'candidate ALTER TABLE'])
    sql('GRANT UPDATE(title) ON library."Shelf" TO observer')
    run('extend', [TABLE, add], 'denied')
    sql('REVOKE UPDATE(title) ON library."Shelf" FROM observer')
    assert run('extend', [TABLE, add]) == ('', [])
    print('table/column/index rename refusal, drift independent of candidate, two versions and privilege change OK')

    unusual = TABLE + """ CREATE INDEX lower_title ON library."Shelf" (lower(title));
    CREATE INDEX partial ON library."Shelf" (title) WHERE title <> '';
    CREATE INDEX backwards ON library."Shelf" (title DESC);
    ALTER TABLE library."Shelf" ADD CONSTRAINT nonempty CHECK (length(title)>0);"""
    c.reset(unusual)
    preserve = ['preserve index Shelf.'+name for name in ['lower_title', 'partial', 'backwards']]
    preserve.append('preserve constraint Shelf.nonempty')
    stmt, _ = run('extend', [unusual], matches=preserve)
    assert stmt == add
    sql(stmt)
    assert run('extend', [unusual, stmt], matches=preserve)[0] == ''
    sql('DROP INDEX library.partial')
    run('extend', [unusual, stmt], 'drift', ['drift missing index Shelf.partial'])
    expr = TABLE + """ALTER TABLE library."Shelf" ALTER title SET DEFAULT lower('A,B|C');"""
    c.reset(expr)
    run('simple', [expr], 'manual', ['preserve column Shelf.title'])
    view = SCHEMA + 'CREATE VIEW library."Shelf" AS SELECT 1 AS title;'
    c.reset(view)
    run('simple', [view], 'manual', ['preserve relation Shelf', 'manual opaque-conflict table Shelf'])
    blocked = TABLE + 'ALTER TABLE library."Shelf" ADD extra text; CREATE INDEX special ON library."Shelf" (lower(extra));'
    c.reset(blocked)
    run('simple', [blocked], 'manual', ['manual opaque-dependency'])
    assert sql("SELECT to_regclass('library.special') IS NOT NULL") == 't'
    c.reset(TABLE + 'CREATE INDEX title_key ON library."Shelf" (lower(title));')
    run('unique', [TABLE + 'CREATE INDEX title_key ON library."Shelf" (lower(title));'], 'manual', ['opaque-conflict'])
    print('expression, descending and partial indexes, check constraint, opaque default and preservation OK')

    nulls = SCHEMA + 'CREATE TABLE library."Shelf"(title text);'
    c.reset(nulls, 'INSERT INTO library."Shelf" VALUES(NULL);')
    required = 'ALTER TABLE "library"."Shelf" ALTER COLUMN "title" SET NOT NULL;'
    sql('REVOKE SELECT ON library."Shelf" FROM observer')
    run('simple', [nulls], 'preflight', approve=[required])
    sql('GRANT SELECT ON library."Shelf" TO observer')
    run('simple', [nulls], 'unsafe', ['unsafe null'], [required])
    sql("""UPDATE library."Shelf" SET title='題名'""")
    run('simple', [nulls], 'review', ['checked null', 'review '+required], ['other'])
    assert run('simple', [nulls], approve=[required])[0].strip() == required
    sql(required)
    assert run('simple', [nulls, required]) == ('', [])
    unique = 'CREATE UNIQUE INDEX "title_key" ON "library"."Shelf" ("title");'
    sql("""INSERT INTO library."Shelf" VALUES('題名')""")
    run('unique', [TABLE], 'unsafe', ['unsafe duplicate'], [unique])
    sql("""TRUNCATE library."Shelf"; INSERT INTO library."Shelf" VALUES('1')""")
    run('unique', [TABLE], 'review', ['checked duplicate'])
    sql(run('unique', [TABLE], approve=[unique])[0])
    assert run('unique', [TABLE, unique]) == ('', [])
    for ty, mode, bad, good in [('bigint', 'integer', '2147483648', '42'),
                                ('timestamp(6)', 'time', '2001-01-01 10:00:00.123456', '2001-01-01'),
                                ('text', 'integer', '001', '1'), ('text', 'integer', 'a', '1')]:
        prior = TABLE.replace('title text', 'title ' + ty)
        c.reset(prior, f"""INSERT INTO library."Shelf" VALUES('{bad}');""")
        run(mode, [prior], 'unsafe', ['unsafe conversion'])
        sql(f"""UPDATE library."Shelf" SET title='{good}'""")
        _, messages = run(mode, [prior], 'review', ['checked conversion'])
        approval = [m.removeprefix('review ') for m in messages if m.startswith('review ')]
        statement, _ = run(mode, [prior], approve=approval)
        sql(statement)
        assert run(mode, [prior, statement]) == ('', [])
    print('nulls, duplicate data, integer overflow, precision loss, text round-trip and review gates OK')

    extra = TABLE + """ALTER TABLE library."Shelf" ADD COLUMN note text;
      CREATE TABLE library."Old"(id integer PRIMARY KEY, obsolete text);
      CREATE INDEX obsolete_idx ON library."Old"(obsolete);
      ALTER TABLE library."Old" ADD CONSTRAINT recurse FOREIGN KEY (id) REFERENCES library."Old"(id) ON DELETE CASCADE ON UPDATE CASCADE;"""
    c.reset(extra, """INSERT INTO library."Old" VALUES(1,'keep'); INSERT INTO library."Shelf" VALUES('x','keep');""")
    run('simple', [extra], 'unsafe', ['unsafe rows', 'unsafe values'])
    sql('TRUNCATE library."Old"; UPDATE library."Shelf" SET note=NULL')
    _, messages = run('simple', [extra], 'review')
    decisions = [m.removeprefix('review ') for m in messages if m.startswith('review ')]
    drop, _ = run('simple', [extra], approve=decisions)
    assert drop.index('DROP CONSTRAINT "recurse"') < drop.index('DROP INDEX') < drop.index('DROP CONSTRAINT "Old_pkey"')
    assert drop.index('DROP COLUMN') < drop.index('DROP TABLE') and 'CASCADE' not in drop
    sql(drop)
    assert run('simple', [extra, drop]) == ('', [])
    assert sql('SELECT title FROM library."Shelf"') == 'x'
    assert shadow_sql(c.env, "SELECT to_regnamespace('library') IS NULL") == 't'
    assert sql("SELECT count(*) FROM pg_stat_activity WHERE usename IN ('observer','replay')") == '0'
    print(c.n, 'diff calls, reverse dependency order, retained data, rollback and closed connections OK')
    return create, add, drop


def constants_and_keys(c):
    count = c.n
    run = c.run
    insert = """INSERT INTO library."Shelf" VALUES('a');"""
    c.reset(TABLE, insert)
    for invalid in ('+1', '-0', '01', '1 ', ' 1', '1.0', '1+1', '1::integer', '１', '2147483648',
                    '-2147483649', '99999999999', '1; SELECT 1'):
        run('default', [TABLE], 'unsupported default', value=invalid)
    run('default', [TABLE], 'unsafe', ['unsafe backfill'], value='')
    for value in ('0', '1', '-1', '2147483647', '-2147483648'):
        c.reset(TABLE, insert)
        ddl, _ = run('default', [TABLE], value=value)
        assert ddl == f'ALTER TABLE "library"."Shelf" ADD COLUMN "rank" integer DEFAULT {value} NOT NULL;\n'
        c.sql(ddl)
        assert c.sql('SELECT rank FROM library."Shelf"') == value
        assert run('default', [TABLE, ddl], value=value) == ('', [])
    change, _ = run('default', [TABLE, ddl], value='23')
    assert change.splitlines() == ['ALTER TABLE "library"."Shelf" ALTER COLUMN "rank" DROP DEFAULT;',
                                   'ALTER TABLE "library"."Shelf" ALTER COLUMN "rank" SET DEFAULT 23;']
    c.sql(change + """INSERT INTO library."Shelf"(title) VALUES('b')""")
    assert c.sql('SELECT rank FROM library."Shelf" ORDER BY title') == '-2147483648\n23'
    assert run('default', [TABLE + ddl, change], value='23') == ('', [])
    expression = TABLE + 'ALTER TABLE library."Shelf" ADD rank integer DEFAULT (1+2) NOT NULL;'
    c.reset(expression)
    run('default', [expression], 'manual', ['preserve column Shelf.rank'], value='3')

    triple = TABLE + 'ALTER TABLE library."Shelf" ADD floor integer NOT NULL, ADD rank integer;'
    unique = 'CREATE UNIQUE INDEX "location" ON "library"."Shelf" ("title", "floor", "rank");'
    c.reset(triple, """INSERT INTO library."Shelf" VALUES ('a',1,1), ('a',1,2), ('a',1,NULL), ('a',1,NULL);""")
    run('triple', [triple], 'review', ['checked duplicate', 'review ' + unique])
    c.sql("""INSERT INTO library."Shelf" VALUES ('a',1,2)""")
    run('triple', [triple], 'unsafe', ['unsafe duplicate'], [unique])
    c.sql("""DELETE FROM library."Shelf" WHERE rank=2""")
    assert run('triple', [triple], approve=[unique])[0].strip() == unique
    c.sql(unique)
    assert run('triple', [triple, unique]) == ('', [])
    for tail in ('"rank" DESC', '"rank" NULLS FIRST', '"rank", (lower(title))', '(rank + 1)'):
        other = triple + unique.replace('"rank"', tail)
        c.reset(other)
        run('triple', [other], 'manual', ['preserve unique Shelf.location'])
    print(c.n - count, 'additional diff calls: int4 limits, expression and backfill refusal, three-column checks OK')
    return ddl, change, unique


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Enable assertions')
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp, cluster(52945) as (env, sql):
        databases(sql)
        baseline = None
        for mode in ('debug', 'release'):
            print(mode)
            exe = build(sdk, Path(tmp).resolve()/mode, FIXTURE.read_text(), mode == 'release')
            cases = Cases(exe, env, sql)
            output = verify(cases), constants_and_keys(cases)
            if baseline:
                assert baseline == output
            baseline = output
        print('Debug/Release SQL identical')
