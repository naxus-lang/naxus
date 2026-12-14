"""Run the PG entry against a fresh, socket-only server. Never use the user's DB."""
import os
from pathlib import Path
from shutil import copytree
from subprocess import run, check_output
from tempfile import TemporaryDirectory


def pg_config(option):
    return Path(check_output(["pg_config", option], text=True).strip())


def test_cqrs(project, sock, db, lib):
    source = Path(project) / "cqrs-strict"
    copytree("examples/cqrs-strict", source)
    run([*db, "-c", """
        CREATE ROLE naxus_reader LOGIN;
        CREATE ROLE naxus_writer LOGIN;
        CREATE TABLE articles(id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY);
        GRANT USAGE ON SCHEMA public TO naxus_reader, naxus_writer;
        GRANT SELECT ON articles TO naxus_reader;
        GRANT SELECT, INSERT ON articles TO naxus_writer;
    """], check=True)
    for role, name in [("reader", "query-settings"), ("writer", "pg-settings")]:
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
        for case in ("success", "throw", "quoted-name", "projection", "wrong-role", "http"):
            run([*db, "-c", "TRUNCATE articles"], check=True)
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
            if case == "quoted-name":
                app = app.replace('table: "articles"', 'table: "articles; DROP TABLE articles"')
            main.write_text(app)
            ir, exe = source / "cqrs.ll", source / "cqrs"
            args = ["--di-stack"] if mode == "stack" else []
            entry = source / "http/main.nx" if case == "http" else main
            extra = ["scripts/cqrs-http-test.c"] if case == "http" else []
            run(["target/debug/naxus", "compile", entry, "-o", ir, *args], check=True)
            run(["llvm-as", ir, "-o", "/dev/null"], check=True)
            run(["xcrun", "clang", "-fsanitize=address", "-Wno-override-module", ir, *extra,
                 "runtime/naxus_pg.c", "runtime/naxus_json.c", "runtime/naxus_rt.c",
                 "runtime/naxus_list.c", "runtime/naxus_map.c", "-I", pg_config("--includedir"),
                 "-L", lib, "-Wl,-rpath,"+str(lib), "-lpq", "-o", exe], check=True)
            result = run([exe], text=True, capture_output=True)
            cfg.write_text(settings)
            if case == "wrong-role":
                assert result.returncode == 255 and not result.stdout and "lifecycle open failed" in result.stderr, result
            elif case == "projection":
                assert result.returncode == 0 and result.stdout.split() == ["42", "1", "2", "3", "1"], result
            elif case == "throw":
                assert result.returncode == 7 and result.stdout.split() == ["0", "0", "1", "1"], result
            elif case == "quoted-name":
                assert result.returncode == 0 and result.stdout.split() == ["0", "-1", "1", "2", "-1"], result
            else:
                assert result.returncode == 0 and result.stdout == (entry.parent / "expected.stdout").read_text(), result
            actual = check_output([*db, "-c", "SELECT count(*) FROM articles"], text=True).strip()
            assert actual == {"throw": "0", "wrong-role": "0", "projection": "3"}.get(case, "2"), (mode, case, actual)
    print("CQRS PostgreSQL: role separation, visibility, CLI/HTTP atomic rollback and quoted names passed")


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
        for case in ("success", "sql-error", "throw"):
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
            if case == "throw":
                # Query on the very same connection inside the mapper. Without
                # rollback it would still see the newly inserted second row.
                (source/"rejected.nx").write_text("struct Rejected { code: double; }")
                (source/"convert.nx").write_text("""import { Pg } from 'stdlib/db/pg';
                import { Interceptor } from 'stdlib/di/interceptor';
                import { Rejected } from './rejected.nx';
                @Interceptor() class Convert {
                  constructor(private pg: Pg) {}
                  error(e: Error) { return 9.0; }
                  error(e: Rejected) {
                    console.log(this.pg.scalar("SELECT count(*) FROM users"));
                    return e.code;
                  }
                }""")
                (source/"pg-service.nx").write_text("""import { Pg } from 'stdlib/db/pg';
                import { Rejected } from './rejected.nx';
                class PgService {
                  constructor(private pg: Pg) {}
                  probe(): double {
                    this.pg.scalar("INSERT INTO users VALUES(2,'bob') RETURNING id");
                    console.log(this.pg.scalar("SELECT count(*) FROM users"));
                    throw new Rejected { code: 7.0 };
                  }
                }""")
                main = source/"main.nx"
                main.write_text("import { UseInterceptor } from 'stdlib/di/use-interceptor';\n"
                                "import { Convert } from './convert.nx';\n" +
                                main.read_text().replace("private tx:", "private mapper: Convert, private tx:")
                                .replace("@Transactional()", "@UseInterceptor(Convert) @Transactional()"))
            ir, exe = source/"app.ll", source/"app"
            run(["target/debug/naxus", "compile", source/"main.nx", "-o", ir], check=True)
            run(["xcrun", "clang", "-fsanitize=address", "-Wno-override-module", ir,
                 "runtime/naxus_pg.c", "runtime/naxus_json.c", "runtime/naxus_rt.c",
                 "runtime/naxus_list.c", "runtime/naxus_map.c", "-I", pg_config("--includedir"),
                 "-L", lib, "-Wl,-rpath,"+str(lib), "-lpq", "-o", exe], check=True)
            result = run([exe], text=True, capture_output=True)
            if case == "sql-error":
                assert result.returncode == 1 and "after failed" in result.stderr, result
            elif case == "throw":
                assert result.returncode == 7 and result.stdout.split() == ["2", "1"], result
            else:
                assert result.returncode == 0 and result.stdout.split() == ["1", "alice"], result
            assert check_output([*db, "-c", "SELECT count(*) FROM users"], text=True).strip() == "1"
        run(["cargo", "test", "--locked", "--offline", "--bin", "naxus", "pg_handle_lifecycle",
             "--", "--ignored"], check=True, env={**os.environ, "NAXUS_TEST_PG_SOCKET": sock})
        test_cqrs(project, sock, db, lib)
        print("PostgreSQL lifecycle, success and rollback passed")
    finally:
        run([*control, "-m", "fast", "stop"], check=True)
