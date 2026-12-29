"""Exercise generated cleanup against the SDK thread runtime, including actual waits."""
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
CANCELLED = 2147483646
CLOSED = 2147483647
QUEUE = "let q = new Channel<int>(1); "
ARRAY = "let values = [3, 4]; let bad = new Channel<int>(1); bad.send(2); "
FAIL = "outer.spawn(() => { return values[bad.receive()]; }); "
THROW = "throw new Point { x: %d, y: %d };"
POINT = "import { Point } from './point.nx';\n"


def cases():
    for depth in (0, 1, 3):
        for op, wait in (("receive", "q.receive();"), ("send", "q.send(10); q.send(20);")):
            for n in range(depth):
                wait = f"Thread.scope(level{n} => {{ {wait} }});"
            yield f"{op}-{depth}", "fail", ARRAY + QUEUE + "Thread.scope(outer => { " + FAIL + wait + " });", 1, 4
    yield "worker", "sibling", ARRAY + QUEUE + """
      Thread.scope(outer => {
        let first = outer.spawn(() => q.receive());
        outer.spawn(() => { return values[bad.receive()]; });
        first.join();
      });""", 2, 4
    yield "nested-worker", "nested", ARRAY + QUEUE + """
      Thread.scope(outer => {
        outer.spawn(() => { return values[bad.receive()]; });
        Thread.scope(inner => {
          inner.spawn(() => q.receive());
        });
      });""", 2, 4
    yield "parent", "parent", ARRAY + QUEUE + """
      Thread.scope(outer => {
        outer.spawn(() => q.receive());
        console.log(values[bad.receive()]);
      });""", 1, 4
    yield "independent", "independent", ARRAY + QUEUE + """
      Thread.scope(outer => {
        outer.spawn(() => q.receive());
        Thread.scope(inner => { inner.spawn(() => { return values[bad.receive()]; }); });
      });""", 2, 4
    yield "normal", "wait", QUEUE + """
      Thread.scope(outer => {
        outer.spawn(() => { q.send(42); });
        Thread.scope(inner => { console.log(q.receive()); });
      });""", 1, 0
    yield "normal-send", "wait", QUEUE + """
      q.send(42);
      Thread.scope(outer => {
        let job = outer.spawn(() => q.receive());
        Thread.scope(inner => { q.send(7); });
        console.log(job.join());
      });""", 1, 0
    yield "early", "parent", QUEUE + """
      Thread.scope(outer => {
        outer.spawn(() => q.receive());
        if (true) { return 42.0; }
      });""", 1, 0
    yield "closed", "plain", QUEUE + """
      q.close();
      Thread.scope(outer => { outer.spawn(() => q.receive()); });""", 1, CLOSED
    yield "method", "plain", QUEUE + """
      q.close();
      Thread.scope(outer => {
        let job = outer.spawn(() => q.receive());
        job.join();
      });""", 1, CLOSED
    yield "parent-priority", "plain", ARRAY + """
      Thread.scope(outer => {
        outer.spawn(() => { %s });
        console.log(values[bad.receive()]);
      });""" % (THROW % (404, 414)), 1, 4
    yield "parent-data", "plain", """
      Thread.scope(outer => {
        outer.spawn(() => { %s });
        %s
      });""" % (THROW % (404, 414), THROW % (303, 313)), 1, 303
    yield "payload-wait", "fail", QUEUE + """
      Thread.scope(outer => {
        outer.spawn(() => { %s });
        Thread.scope(inner => { q.receive(); });
      });""" % (THROW % (505, 515)), 1, 505
    for name, join, expected in (("implicit", "", 101), ("explicit", "b.join();", 202)):
        yield name, "reverse", """
          Thread.scope(s => {
            let a = s.spawn(() => { %s });
            let b = s.spawn(() => { %s });
            %s
          });""" % (THROW % (101, 111), THROW % (202, 212), join), 2, expected


def build_observer(runtime, tmp, opt, fail_second=False):
    flags = ["/usr/bin/clang", "-Wno-override-module", f"-O{opt}", "-fsanitize=address,undefined",
             "-DNX_TRACK_THREADS", "-DNX_CORE_ONLY", "-include", ROOT / "scripts/track-alloc.h",
             "-I", runtime]
    if fail_second:
        flags.append("-DNX_TEST_FAIL_SECOND")
    sources = [Path(__file__).with_name("observe-channel.c"), runtime / "naxus_rt.c",
               runtime / "naxus_list.c", ROOT / "scripts/track-alloc.c"]
    subprocess.run([*flags, "-c", *sources], cwd=tmp, check=True)
    return [*flags[:4], *(tmp / (src.stem + ".o") for src in sources)]


def execute(sdk, tmp, name, order, body, flags):
    main = tmp / "main.nx"
    if name == "method":
        body = "work(): int { " + body + " return 9; } run() { console.log(this.work());"
    else:
        body = "run() {\n" + body
    main.write_text((POINT if "Point" in body else "") + "class App { " + body + "\nreturn 0.0; } }\n")
    ir = tmp / "main.ll"
    app = tmp / "app"
    env = dict(os.environ, NAXUS_SDK=str(sdk), ORDER=order)
    subprocess.run([sdk / "bin/naxus", "compile", main, "-o", ir], env=env, cwd=tmp, check=True, timeout=30)
    # As in check-m21, count the IR and runtime allocations together.
    tracked = tmp / "tracked.ll"
    tracked.write_text(re.sub(r"@(malloc|free)\(", r"@tracked_\1(", ir.read_text()))
    subprocess.run([*flags, tracked, "-o", app], cwd=tmp, check=True)
    return subprocess.run([app], env=env, cwd=tmp, capture_output=True, text=True, timeout=5)


def outcome(name, expected):
    if name == "early":
        return 42, ""
    return (1, "") if expected else (0, "42\n")


def verify(name, order, jobs, expected, result):
    log = result.stderr.splitlines()
    assert (result.returncode, result.stdout) == outcome(name, expected), result
    assert "live=0" in log and f"done {jobs}/{jobs} waits 0" in log, result
    assert not re.search("Sanitizer|runtime error:", result.stderr), result
    if order in ("wait", "fail", "parent", "sibling", "nested", "independent"):
        assert "waiting" in log, result
    if order == "independent":
        assert "unrelated still waiting" in log, result
    if name.startswith(("receive-", "send-")):
        assert f"cancel depth {name[-1]}" in log, result
        assert log.count(f"enter {CANCELLED} 0 0") == int(name[-1]) + 1, result
    if name in ("worker", "nested-worker", "parent", "independent", "early"):
        assert f"child {CANCELLED} 0 0" in log, result
    if name == "parent-priority":
        assert "enter 4 0 0" in log and any(line.endswith(" 404 414") for line in log), result
    if name in ("parent-data", "payload-wait"):
        code = int(next(line.split()[1] for line in log if line.startswith("child ")))
        assert code >= 11 and f"leave {code} {expected} {expected + 10}" in log, result
        if name == "parent-data":
            assert f"enter {code} 303 313" in log and f"child {code} 404 414" in log, result
        else:
            assert f"enter {CANCELLED} 0 0" in log and "cancel depth 1" in log, result
        expected = code
    elif order == "reverse":
        children = [line.split() for line in log if line.startswith("child ")]
        assert [child[2:] for child in children] == [["202", "212"], ["101", "111"]], result
        code = int(children[0][1])
        assert code >= 11 and int(children[1][1]) == code, result
        assert f"leave {code} {expected} {expected + 10}" in log, result
        expected = code
    elif name != "early":
        assert f"leave {expected} 0 0" in log, result
    reports = [line for line in log if line.startswith("report ")]
    if expected:
        assert reports == [f"report {expected} joined {jobs}/{jobs} waits 0"], result
        assert log.index(reports[0]) > max(i for i, line in enumerate(log) if line.startswith("leave ")), result
        assert "naxus: unhandled error" in log, result
    else:
        assert not reports, result


def native(sdk, tmp, name, expected, opt):
    # Check the production binary separately, without any instrumentation.
    project = tmp / "native"
    (project / "main.nx").write_bytes((tmp / "main.nx").read_bytes())
    env = dict(os.environ, NAXUS_SDK=str(sdk))
    profile, flags = ("release", ["--release"]) if opt else ("debug", [])
    subprocess.run([sdk / "bin/naxus", "build", *flags], cwd=project, env=env, capture_output=True,
                   check=True, timeout=30)
    result = subprocess.run([project / "out" / profile / "app"], cwd=project, env=env,
                            capture_output=True, text=True, timeout=5)
    assert (result.returncode, result.stdout) == outcome(name, expected), (name, result)
    assert result.stderr == ("naxus: unhandled error\n" if expected else ""), (name, result)


def check_cancellation(sdk):
    with TemporaryDirectory(prefix="cancel-") as folder:
        tmp = Path(folder).resolve()
        project = tmp / "native"
        project.mkdir()
        (project / "naxus.toml").write_text('name="app"\nversion="1"\nentry="main.nx"\ntarget="native"\n')
        for path in (tmp, project):
            (path / "point.nx").write_bytes((ROOT / "examples/thread-ownership/point.nx").read_bytes())
        for opt in (0, 2):
            flags = build_observer(sdk / "runtime", tmp, opt)
            for name, order, body, jobs, expected in cases():
                verify(name, order, jobs, expected, execute(sdk, tmp, name, order, body, flags))
                native(sdk, tmp, name, expected, opt)
            print(f"Channel cancellation: {len(list(cases()))} cases at O{opt}")
        # A worker may not hand off an owning record as a flat payload.
        (tmp / "detail.nx").write_text("struct Detail { reason: string; }")
        main = tmp / "main.nx"
        main.write_text("""import { Detail } from './detail.nx';
class App {
  run() {
    Thread.scope(s => { s.spawn(() => { throw new Detail { reason: "fail" }; }); });
    return 0.0;
  }
}
""")
        for args in (["check", main], ["compile", main, "-o", tmp / "rejected.ll"]):
            rejected = subprocess.run([sdk / "bin/naxus", *args], cwd=tmp, text=True,
                                      env=dict(os.environ, NAXUS_SDK=str(sdk)), capture_output=True, timeout=30)
            assert rejected.returncode == 1, rejected
            assert "expected numeric worker error record" in rejected.stdout + rejected.stderr, rejected
        assert not (tmp / "rejected.ll").exists()


if __name__ == "__main__":
    check_cancellation(Path(sys.argv[1]).resolve())
