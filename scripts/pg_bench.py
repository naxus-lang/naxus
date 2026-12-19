"""Called only by test-pg-isolated. Compare an archived compiler and its libraries."""
from pathlib import Path
from shutil import copytree
from statistics import median
from subprocess import check_output, run
from time import perf_counter_ns


def compare(project, baseline, sock, db, include, lib):
    run([*db, "-c", "INSERT INTO users SELECT i, '記事' || i::text FROM generate_series(2,500) i"], check=True)
    programs = {}
    builds = {}
    for name, root in (("before", Path(baseline)), ("after", Path.cwd())):
        old = name == "before"
        folder = Path(project).resolve() / name
        folder.mkdir()
        copytree(root / "packages", folder / "packages")
        if old and (root / "stdlib").is_dir():
            copytree(root / "stdlib", folder / "stdlib")
        src = folder / "pg"
        copytree(root / ("pg" if old else "examples/pg"), src)
        (src / "pg-settings.nx").write_text('class PgSettings { conninfo() { return "host=' + sock +
                                            ' user=postgres dbname=postgres"; } }')
        (src / "clock-ffi.nx").write_text("extern function nx_bench_start(): void; extern function nx_bench_int(n: int): void;")
        service = src / "pg-service.nx"
        service.write_text("import { nx_bench_start, nx_bench_int } from './clock-ffi.nx';\n" +
                           service.read_text().split("  probe()")[0] + """
  probe() {
    let users = Tables.users;
    this.pg.from(users).select(users.id, users.name).many();
    let total = 0;
    nx_bench_start();
    for (let i = 0; i < 100; i = i + 1) {
      let rows = this.pg.from(users).select(users.id, users.name).many();
      total = total + rows.length();
    }
    nx_bench_int(total);
    return 0.0;
  }
}""")
        ir = folder / "bench.ll"
        builds[name] = [root / ("naxus" if old else "target/debug/naxus"), "compile", src / "main.nx", "-o", ir]
        check_output(builds[name], stderr=-1)
        runtime = [root / "runtime" / ("naxus_" + n + ".c") for n in ("json", "rt", "map", "list")]
        original = ir.read_text()
        for mode in ("db", "conversion", "profile"):
            text = original
            exe = folder / mode
            extra = []
            # Cache the first SELECT result, outside the timed region. Transactions still run.
            if mode == "conversion":
                extra += ["scripts/pg-cache-fixture.c"]
                text = text.replace("@PQexec(", "@cached_exec(").replace("@PQclear(", "@cached_clear(")
            if old:
                wrapper = folder / "baseline.c"
                body = (root / "runtime" / "naxus_pg.c").read_text()
                if mode == "conversion":
                    body = "#define PQexec cached_exec\n#define PQclear cached_clear\n" + body
                wrapper.write_text(body)
                extra += [wrapper]
            if mode == "profile":
                for fn in ("malloc", "free", "aligned_alloc"):
                    text = text.replace("@"+fn+"(", "@tracked_"+fn+"(")
                extra += ["-include", "scripts/track-alloc.h", "-DNX_ALLOC_PROFILE", "scripts/track-alloc.c"]
            ir.write_text(text)
            run(["xcrun", "clang", "-O2", "-Wno-override-module", ir, *runtime, "scripts/runtime-clock.c",
                 *extra, "-I", include, "-L", lib, "-Wl,-rpath,"+str(lib), "-lpq", "-o", exe], check=True)
            if mode == "profile":
                p = run([exe], text=True, capture_output=True, check=True)
                print(name, p.stderr.strip(), flush=True)
                assert p.stderr.endswith("remaining=0 live=0\n"), p
            else:
                programs[name, mode] = exe
    samples = {}
    for i in range(12):
        for name in list(builds)[::1 if i % 2 else -1]:
            for mode in ("compile", "db", "conversion"):
                if mode == "compile":
                    start = perf_counter_ns()
                    check_output(builds[name], stderr=-1)
                    ns = perf_counter_ns() - start
                else:
                    ns, total = map(int, check_output([programs[name, mode]]).split())
                    assert total == 50000
                if i >= 2:
                    samples.setdefault((name, mode), []).append(ns / 1e6)
    for key, values in sorted(samples.items()):
        print(*key, round(median(values), 3), "ms")
