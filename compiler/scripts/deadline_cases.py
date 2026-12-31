"""M22.5 deadline contract, using generated Naxus IR and both event drivers."""
import re
from subprocess import check_output, run

from split_build import ROOT, clang_path


def cases():
    for delay, limit, error, elapsed in (
        (0, 0, 0, 0), (2, 0, -11, 0), (2, 2, 0, 2),
        (4, 2, -11, 2), (2, 4, 0, 2), (2, None, 0, 2),
    ):
        expr = f"Task.sleep({delay})"
        if limit is not None:
            expr += f".timeout({limit})"
        yield f"class App {{ async run() {{ await {expr}; return 42.0; }} }}", error, -1 if error else 42, elapsed
        yield f"""class App {{
          async a(): Future<int> {{ await {expr}; return 42; }}
          async b(): Future<int> {{ await Task.sleep(0); return 1; }}
          async run() {{
            let [a, b] = await Task.allSettled([this.a(), this.b()]);
            if (a.ok) {{ return double(a.value); }} else {{ return double(a.error); }}
            return 1.0;
          }}
        }}""", 0, error or 42, elapsed
    yield """class App { async run() {
      let task = Task.sleep(0).timeout(0); await task; return 42.0;
    } }""", 0, 42, 0
    yield """class App {
      async work(): Future<int> { await Task.yield(); return 42; }
      async run() { let n = await this.work().timeout(0); return double(n); }
    }""", -11, -1, 0
    yield """class App { async run() {
      let c = new AbortController(); c.abort();
      await Task.sleep(0, c.signal).timeout(0); return 42.0;
    } }""", -12, -1, 0
    for expr in ("Task.sleep(-1)", "Task.sleep(2).timeout(-1)"):
        yield f"class App {{ async run() {{ await {expr}; return 42.0; }} }}", -13, -1, 0


def check_io_limits(compile_case, ir):
    # File, line and socket operations use the same limit slot. Compile only.
    compile_case("""class App { async run() {
      let data = await Task.readTextAsync("in");
      await Task.writeTextAsync("out", data);
      for await (let line of Task.readLinesAsync("in")) { console.log(line); }
      let server = await Task.listenAsync("127.0.0.1", 0);
      let peer = await Task.acceptAsync(server).timeout(0);
      let msg = await Task.readSocketAsync(peer);
      await Task.writeSocketAsync(peer, msg);
      Task.closeSocket(peer); Task.closeSocket(server);
      return 0.0;
    } }""", "--entry", "host")
    calls = re.findall(r"@nx_async_(cmd|net)\(ptr [^,]+, i32 (\d+), i64 [^,]+, i64 ([^,]+),", ir.read_text())
    for driver, op in [("cmd", n) for n in range(2, 7)] + [("net", 22)]:
        assert (driver, str(op), "-1") in calls, calls
    assert any(d == "net" and op == "24" and limit.startswith("%") for d, op, limit in calls), calls


def check_deadlines(directory, compile_case, ir):
    check_io_limits(compile_case, ir)
    check_timer_cases(directory, compile_case, ir, False)


def check_timer_cases(directory, compile_case, ir, self_hosted):
    runtime = ROOT / "runtime"
    source = ROOT / "scripts/test-deadlines.c"
    clang = clang_path()
    exe = directory / "deadlines"
    drivers = {}
    for driver in ("clock", "reactor"):
        flags = [clang, "-O2", "-I", runtime, source]
        if driver == "reactor":
            flags.extend(["-DTEST_REACTOR", "-DNX_ASYNC_FILES=0",
                          "-DNX_ASYNC_LINES=0", "-DNX_ASYNC_SOCKETS=0"])
        obj = directory / f"{driver}.o"
        run([*flags, "-c", "-o", obj], check=True)
        drivers[driver] = obj
        run([*flags, "-DTEST_ABI", "-o", exe], check=True)
        run([exe], timeout=5, check=True)

    entries = (("host", "clock"), ("baremetal", "clock"), ("host", "reactor"))
    if not self_hosted:
        # Encode notification order and count. The driver repeats each case at 0, 1 and 1000 ms.
        for delay, inputs, end, value, elapsed in (
            (0, "s.next(42);", "", 42, 0),
            (0, "s.next(42);", "await sub.join();", 42, 0),
            (0, "s.next(12); s.next(42);", "", 1242, 0),
            (0, "s.next(12); s.next(42);", "await sub.join();", 1242, 0),
            (0, "s.next(42);", "sub.unsubscribe();", 0, 0),
            (0, "", "await sub.join();", 0, 0),
            (0, "s.next(42);", "await sub.unsubscribeAsync();", 0, 0),
            (0, "s.next(12); s.next(42);", "await sub.join(); await sub.join(); s.complete();", 1242, 0),
            (5, "s.next(12); await Task.sleep(4); s.next(42);", "await sub.join();", 42, 9),
            (5, "s.next(12); await Task.sleep(5); s.next(42);", "await sub.join();", 1242, 10),
            (5, "s.next(12); await Task.sleep(6); s.next(42);", "await sub.join();", 1242, 11),
            (5, "s.next(42); await Task.sleep(2);", "await sub.join();", 42, 5),
            (5, "s.next(42); await Task.sleep(6);", "await sub.join();", 42, 6),
            (2, "s.next(12); s.next(42);", "", 42, 0),
            (2, "s.next(12); s.next(42);", "await sub.join();", 42, 2),
        ):
            program = f"""class App {{
              private last: int;
              record(x: int): void {{ this.last = this.last * 100 + x; }}
              async run() {{
                let s = new Subject<int>();
                let sub = s.debounce({delay}).subscribe(x => this.record(x));
                {inputs} {end} s.complete();
                return double(this.last);
              }}
            }}"""
            for entry, driver in entries:
                extra = ["--async-driver", "clock"] if driver == "clock" else []
                compile_case(program, "--entry", entry, *extra)
                run([clang, "-O2", ir, drivers[driver], "-o", exe], check=True)
                actual = check_output([exe], timeout=5, text=True)
                assert actual == f"0 {value} {elapsed}\n" * 3, (program, entry, driver, actual)

    for program, status, value, elapsed in cases():
        for entry, driver in entries:
            extra = ["--async-driver", "clock"] if driver == "clock" else []
            compile_case(program, "--entry", entry, *extra)
            text = ir.read_text()
            # Controllers and untimed sleeps share the registration ABI.
            # Timed calls pass a computed absolute timestamp, including zero.
            limits = re.findall(r"@nx_async_cmd\(ptr [^,]+, i32 [17], i64 [^,]+, i64 ([^,]+),", text)
            count = program.count("Task.sleep") + program.count("new AbortController")
            timed = int(".timeout(" in program and "Task.sleep" in program)
            if self_hosted and "allSettled" in program:
                # The frame receives its inherited limit at dispatch. Verify
                # all incoming arguments before resolving that SSA parameter.
                inherited = re.findall(r"call i64 @event\.[^(]+\(ptr [^,]+, ptr %ev.scope, i64 \d+, i64 ([^,]+),", text)
                assert inherited == ["-1", "-1"], inherited
                limits = ["-1" if v == "%ev.limit" else v for v in limits]
            assert len(limits) == count and limits.count("-1") == count - timed, limits
            assert all(v == "-1" or v.startswith("%") for v in limits), limits
            assert ("i32 8, i64" in text) == (".timeout(" in program)
            assert ("i32 18, i64" in text) == ("Task.yield" in program)
            queued = "allSettled" in program or (self_hosted and "this.work()" in program)
            assert ("call void @nx_async_wake" in text) == queued
            if self_hosted:
                assert "@nx_tasks_" not in text and "@malloc" not in text
                assert ("switch i64 %pc" in text) == queued
                assert "i32 99, i64" in text
            run([clang, "-Wno-override-module", "-O2", ir, drivers[driver], "-o", exe], check=True)
            actual = check_output([exe], timeout=5, text=True)
            expected = f"{status} {value} {elapsed}\n" * 3
            assert actual == expected, (program, driver, entry, expected, actual)
    print("M22.5 deadline IR, clock host/baremetal and reactor passed", flush=True)
