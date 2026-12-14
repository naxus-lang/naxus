"""Run the PG entry against a fresh, socket-only server. Never use the user's DB."""
import os
import json
from pathlib import Path
from shutil import copytree
from subprocess import run, check_output
from tempfile import TemporaryDirectory


def pg_config(option):
    return Path(check_output(["pg_config", option], text=True).strip())


def test_cqrs(project, sock, db, lib):
    source = Path(project) / "cqrs-strict"
    copytree("examples/cqrs-strict", source)
    run([*db, "-c", (source / "schema.sql").read_text()], check=True)
    for name in ("query-settings", "pg-settings"):
        cfg = source / (name + ".nx")
        cfg.write_text(cfg.read_text().replace('dbname=naxus_cqrs', 'host=' + sock + ' dbname=postgres'))
    reader = list(db)
    reader[reader.index("-U") + 1] = "naxus_reader"
    denied = run([*reader, "-c", "INSERT INTO articles DEFAULT VALUES"], capture_output=True)
    assert denied.returncode != 0 and b"permission denied" in denied.stderr, denied
    # Verify isolation: the reader cannot see either uncommitted insert.
    main = source / "main.nx"
    original = main.read_text()
    for mode in ("arena", "stack"):
        for case in ("success", "throw", "bounds", "execute-failure", "quoted-name", "projection", "wrong-role", "filters", "export", "http"):
            run([*db, "-c", "TRUNCATE articles RESTART IDENTITY"], check=True)
            if case == "export":
                (source / "articles.jsonl").unlink(missing_ok=True)
                run([*db, "-c", r"""INSERT INTO articles(title,body,version)
                    VALUES ('A日𐐀', E'first\nsecond', 3), ('記事', 'body', 7)"""], check=True)
            if case == "projection":
                run([*db, "-c", "INSERT INTO articles OVERRIDING SYSTEM VALUE VALUES (42)"], check=True)
            cfg = source / "query-settings.nx"
            settings = cfg.read_text()
            if case == "wrong-role":
                cfg.write_text(settings.replace("naxus_reader", "naxus_writer"))
            app = original
            if case == "throw":
                app = app.replace("let second = new AddArticle { reject: false }",
                                  "let second = new AddArticle { reject: true }")
            repo = source / "article-command-repository.nx"
            original_repo = repo.read_text()
            if case == "bounds":
                # Fail after writing a row. The array index must be checked at runtime.
                repo.write_text(original_repo.replace("return id;", "let row = [id]; let index = int(id); return row[index];"))
            if case == "execute-failure":
                # A failed non-returning statement must roll back the preceding insert.
                repo.write_text(original_repo.replace("return id;", 'this.db.execute("UPDATE articles SET version=version+1"); this.db.execute("UPDATE missing_table SET id=1"); return id;'))
            if case == "quoted-name":
                app = app.replace('table: "articles"', 'table: "articles; DROP TABLE articles"')
            if case == "filters":
                run([*db, "-c", "INSERT INTO articles(title) VALUES (''),('Naxus'),('A日𐐀')"], check=True)
                app = """import { ArticleFilter } from './article-filter.nx';
import { ListArticles } from './list-articles.nx';
""" + app[:app.index("    let firstArticle")] + """
    let all = this.queries.execute(new ListArticles { filter: ArticleFilter.All });
    let blank = this.queries.execute(new ListArticles { filter: ArticleFilter.Title("") });
    let named = this.queries.execute(new ListArticles { filter: ArticleFilter.Title("Naxus") });
    let none = this.queries.execute(new ListArticles { filter: ArticleFilter.Title("unknown") });
    let unicode = this.queries.execute(new ListArticles { filter: ArticleFilter.Title("A日𐐀") });
    let article = unicode[0];
    console.log(article.title.indexOf("日"));
    console.log(article.title.substring(1, 3));
    console.log(article.title);
    console.log(Json.encode(all));
    console.log(Json.encode(blank));
    console.log(Json.encode(named));
    console.log(Json.encode(none));
    return 0.0;
  }
}"""
            main.write_text(app)
            ir, exe = source / "cqrs.ll", source / "cqrs"
            args = ["--di-stack"] if mode == "stack" else []
            entry = source / "http/main.nx" if case == "http" else main
            extra = ["scripts/cqrs-http-test.c"] if case == "http" else []
            if case == "export":
                entry = source / "export/main.nx"
                extra = ["runtime/naxus_io.c", "-liconv"]
            run(["target/debug/naxus", "compile", entry, "-o", ir, *args], check=True)
            run(["llvm-as", ir, "-o", "/dev/null"], check=True)
            run(["xcrun", "clang", "-fsanitize=address", "-Wno-override-module", ir, *extra,
                 "runtime/naxus_pg.c", "runtime/naxus_json.c", "runtime/naxus_rt.c",
                 "runtime/naxus_list.c", "runtime/naxus_map.c", "-I", pg_config("--includedir"),
                 "-L", lib, "-Wl,-rpath,"+str(lib), "-lpq", "-o", exe], check=True)
            result = run([exe.resolve()], cwd=source, text=True, capture_output=True)
            cfg.write_text(settings)
            repo.write_text(original_repo)
            if case in ("bounds", "execute-failure"):
                assert result.returncode == 1 and "unhandled error" in result.stderr, result
            elif case == "wrong-role":
                assert result.returncode == 255 and not result.stdout and "lifecycle open failed" in result.stderr, result
            elif case == "export":
                assert result.returncode == 0, (result, (source / "articles.jsonl").read_bytes())
                expected = {(1, "A日𐐀", "first\nsecond", 3), (2, "記事", "body", 7)}
                for text in ((source / "articles.jsonl").read_text(), result.stdout):
                    rows = [json.loads(line) for line in text.splitlines()]
                    assert len(rows) == 2 and {(r["id"], r["title"], r["body"], r["version"]) for r in rows} == expected, rows
            elif case == "http":
                assert result.returncode == 0, result
                lines = result.stdout.splitlines()
                assert lines[:4] == (entry.parent / "expected.stdout").read_text().splitlines(), result
                assert [line.split(" ")[0] for line in lines[4:]] == [
                    "201", "200", "409", "404", "500", "200", "200", "400", "201", "200"], result
                utf8, fetched = [json.loads(line.split(" ", 1)[1]) for line in lines[-2:]]
                assert utf8 == fetched and utf8["title"] == "A日𐐀", result
                created, updated, found, all_rows = [json.loads(lines[i].split(" ", 1)[1]) for i in (4, 5, 9, 10)]
                assert created["id"] == updated["id"] and created["title"] == "123", created
                assert created["version"] == 1 and updated["version"] == 2
                assert created["createdAt"] == updated["createdAt"]
                assert created["updatedAt"] != updated["updatedAt"]
                assert updated["title"] == "Naxus's \"記事\"" and updated["body"] == "a\nb", updated
                assert updated == found and found in all_rows and len(all_rows) == 3, result
            elif case == "filters":
                assert result.returncode == 0, result
                lines = result.stdout.splitlines()
                assert lines[:3] == ["1", "日𐐀", "A日𐐀"], result
                ids = [{a["id"] for a in json.loads(line)} for line in lines[3:]]
                assert ids == [{1, 2, 3}, {1}, {2}, set()], result
            elif case == "projection":
                assert result.returncode == 0 and result.stdout.split() == ["42", "1", "1", "2", "1"], result
            elif case == "throw":
                assert result.returncode == 7 and result.stdout.split() == ["0", "0", "1", "1"], result
            elif case == "quoted-name":
                assert result.returncode == 0 and result.stdout.split() == ["0", "-1", "1", "2", "-1"], result
            else:
                assert result.returncode == 0 and result.stdout == (entry.parent / "expected.stdout").read_text(), result
            actual = check_output([*db, "-c", "SELECT count(*) FROM articles"], text=True).strip()
            assert actual == {"http": "4", "filters": "3", "execute-failure": "0", "bounds": "0", "throw": "0", "wrong-role": "0", "projection": "3"}.get(case, "2"), (mode, case, actual)
    print("CQRS PostgreSQL: role separation, visibility, JSON Lines export, CLI/HTTP atomic rollback and quoted names passed")


bin_dir = pg_config("--bindir")
with TemporaryDirectory() as sock, TemporaryDirectory(dir="out") as project:
    data = Path(sock) / "data"
    source = Path(project) / "pg"
    copytree("examples/pg", source)
    run([bin_dir/"initdb", "-D", data, "-U", "postgres", "--no-sync", "--locale=C", "-E", "UTF8", "-A", "trust"],
        check=True)
    with (data/"postgresql.conf").open("a") as config:
        config.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{sock}'\n")
    control = [bin_dir/"pg_ctl", "-D", data, "-w"]
    run([*control, "-l", Path(sock)/"server.log", "start"], check=True)
    try:
        db = [bin_dir/"psql", "-X", "-h", sock, "-U", "postgres", "-d", "postgres",
              "-v", "ON_ERROR_STOP=1", "-At"]
        run([*db, "-c", "CREATE TABLE users(id integer PRIMARY KEY, name text NOT NULL); "
                         "INSERT INTO users VALUES(1, 'alice')"], check=True)
        (source/"pg-settings.nx").write_text(
            'class PgSettings { conninfo() { return "host=' + sock +
            ' user=postgres dbname=postgres"; } }')
        lib = pg_config("--libdir")
        run([*db, "-c", "CREATE TABLE invoices(amount numeric(36,10) NOT NULL)"], check=True)
        main = source / "main.nx"
        base_main = main.read_text()
        for case in ("success", "decimal", "decimal-rollback", "sql-error", "throw", "substring"):
            main.write_text(base_main)
            if case in ("decimal", "decimal-rollback"):
                (source / "invoice.nx").write_text("struct Invoice { amount: decimal; }")
                (source / "schema/tables.nx").write_text("""import { Schema } from 'packages/naxus-db-orm/schema';
                namespace Tables {
                  const invoices = Schema.table("invoices", { amount: Schema.decimal() });
                }""")
                service = """import { Pg } from 'stdlib/db/pg';
                import { Invoice } from './invoice.nx';
                import { Tables } from './schema/tables.nx';
                class PgService {
                  constructor(private pg: Pg) {}
                  probe() {
                    let amount = 9999999999999999.99m * 9999999999.99999999m;
                    let invoice = new Invoice { amount: amount };
                    let sql = "INSERT INTO invoices VALUES (($1::jsonb->>'amount')::numeric) RETURNING amount";
                    let inserted = Json.decode<List<Invoice>>(this.pg.boundRows(sql, Json.encode(invoice)));
                    if (Json.peekDecodeOk() == false) { return 2.0; }
                    if (inserted[0].amount != amount) { return 3.0; }
                    let rows: List<Invoice> = this.pg.from(Tables.invoices).select(Tables.invoices.amount).many();
                    console.log(rows[0].amount);
                    if (rows[0].amount != amount) { return 4.0; }
                    return 0.0;
                  }
                }"""
                if case == "decimal-rollback":
                    service = service.replace("return 0.0;", "console.log(amount / 0m); return 0.0;")
                (source / "pg-service.nx").write_text(service)
            if case == "sql-error":
                (source/"pg-service.nx").write_text("""import { Pg } from 'stdlib/db/pg';
                class PgService {
                  constructor(private pg: Pg) {}
                  probe() {
                    this.pg.scalar("INSERT INTO users VALUES(2,'bob') RETURNING id");
                    this.pg.scalar("SELECT 1/0");
                    return 0.0;
                  }
                }""")
            if case in ("throw", "substring"):
                # Query on the very same connection inside the mapper. Without
                # rollback it would still see the newly inserted second row.
                if case == "substring":
                    error_type, module = "BoundsError", "stdlib/collections/bounds-error"
                    exit_code = "double(e.code)"
                    trigger = """let end = int(this.pg.scalar("SELECT count(*) FROM users"));
                    console.log("日".substring(0, end));
                    return 0.0;"""
                else:
                    (source/"rejected.nx").write_text("struct Rejected { code: double; }")
                    error_type, module = "Rejected", "./rejected.nx"
                    exit_code = "e.code"
                    trigger = "throw new Rejected { code: 7.0 };"
                error_import = f"import {{ {error_type} }} from '{module}';"
                (source/"convert.nx").write_text(f"""import {{ Pg }} from 'stdlib/db/pg';
                import {{ Interceptor }} from 'stdlib/di/interceptor';
                {error_import}
                @Interceptor() class Convert {{
                  constructor(private pg: Pg) {{}}
                  error(e: Error) {{ return 9.0; }}
                  error(e: {error_type}) {{
                    console.log(this.pg.scalar("SELECT count(*) FROM users"));
                    return {exit_code};
                  }}
                }}""")
                (source/"pg-service.nx").write_text(f"""import {{ Pg }} from 'stdlib/db/pg';
                {error_import}
                class PgService {{
                  constructor(private pg: Pg) {{}}
                  probe(): double {{
                    this.pg.scalar("INSERT INTO users VALUES(2,'bob') RETURNING id");
                    console.log(this.pg.scalar("SELECT count(*) FROM users"));
                    {trigger}
                  }}
                }}""")
                main.write_text("import { UseInterceptor } from 'stdlib/di/use-interceptor';\n"
                                "import { Convert } from './convert.nx';\n" +
                                main.read_text().replace("private tx:", "private mapper: Convert, private tx:")
                                .replace("@Transactional()", "@UseInterceptor(Convert) @Transactional()"))
            ir, exe = source/"app.ll", source/"app"
            run(["target/debug/naxus", "compile", source/"main.nx", "-o", ir], check=True)
            run(["llvm-as", ir, "-o", "/dev/null"], check=True)
            run(["xcrun", "clang", "-fsanitize=address", "-Wno-override-module", ir,
                 "runtime/naxus_pg.c", "runtime/naxus_json.c", "runtime/naxus_rt.c",
                 "runtime/naxus_list.c", "runtime/naxus_map.c", "-I", pg_config("--includedir"),
                 "-L", lib, "-Wl,-rpath,"+str(lib), "-lpq", "-o", exe], check=True)
            result = run([exe], text=True, capture_output=True)
            if case in ("decimal", "decimal-rollback"):
                expected = "99999999999999999800000000.0000000001"
                assert result.stdout.strip() == expected, result
                assert result.returncode == (1 if case == "decimal-rollback" else 0), result
                if case == "decimal-rollback":
                    assert "unhandled error" in result.stderr, result
                assert check_output([*db, "-c", "SELECT amount FROM invoices"], text=True).splitlines() == [expected]
            elif case == "sql-error":
                assert result.returncode == 1 and "after failed" in result.stderr, result
            elif case in ("throw", "substring"):
                expected = 7 if case == "throw" else 2
                assert result.returncode == expected and result.stdout.split() == ["2", "1"], result
            else:
                assert result.returncode == 0 and result.stdout.split() == ["1", "alice"], result
            assert check_output([*db, "-c", "SELECT count(*) FROM users"], text=True).strip() == "1"
        print("PostgreSQL decimal: numeric(36,10) RETURNING, typed projection and rollback passed")
        run(["cargo", "test", "--locked", "--offline", "--bin", "naxus", "pg_handle_lifecycle",
             "--", "--ignored"], check=True, env={**os.environ, "NAXUS_TEST_PG_SOCKET": sock})
        test_cqrs(project, sock, db, lib)
        print("PostgreSQL lifecycle, UTF-8 article round trip and substring rollback passed")
    finally:
        run([*control, "-m", "fast", "stop"], check=True)
