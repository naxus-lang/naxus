"""Run the PG entry against a fresh, socket-only server. Never use the user's DB."""
import os
from pathlib import Path
from shutil import copytree
from subprocess import run, check_output
from tempfile import TemporaryDirectory


def pg_config(option):
    return Path(check_output(["pg_config", option], text=True).strip())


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
        print("PostgreSQL lifecycle, success and rollback passed")
    finally:
        run([*control, "-m", "fast", "stop"], check=True)
