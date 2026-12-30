"""Run the self-hosted compiler against the shared M22.5 deadline contract."""
import os
from pathlib import Path
from subprocess import TimeoutExpired, check_output, run
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deadline_cases import check_timer_cases
from split_build import ROOT, clang_path
from standalone import BOARD

# Each activation needs its own saved value and two distinct resume points.
# If execution is serialized these waits take 42 ms instead of 40 ms.
OVERLAP = """class App {
  async work(n: int): Future<int> {
    let saved = n + 1;
    await Task.yield();
    await Task.sleep(n).timeout(50);
    return saved - 1;
  }
  async run() {
    let [a, b] = await Task.allSettled([this.work(40), this.work(2)]);
    if (a.ok) { if (b.ok) { return double(a.value + b.value); } }
    return 1.0;
  }
}"""
MIXED = """class App {
  async work(n: int): Future<int> {
    await Task.sleep(1);
    await Task.sleep(n).timeout(3);
    return n;
  }
  async run() {
    let [a, b] = await Task.allSettled([this.work(5), this.work(2)]);
    if (a.ok) { return 2.0; } else {
      if (b.ok) { return double(b.value - a.error); }
    }
    return 1.0;
  }
}"""
SAVED = """class App {
  async work(n: int): Future<int> {
    let c = new AbortController();
    let task = Task.sleep(n, c.signal).timeout(n);
    await Task.sleep(2);
    if (n == 0) { c.abort(); }
    await task;
    return n;
  }
  async run() {
    await Task.yield();
    let [a, b] = await Task.allSettled([this.work(0), this.work(3)]);
    if (a.ok) { return 1.0; } else {
      if (b.ok) { return double(b.value - a.error); }
    }
    return 2.0;
  }
}"""

# A loaded timeout is i32, while both the outer deadline and the signal
# travel through the clock ABI as i64. A constant would hide a width mismatch.
CHILD = """class App {
  async work(n: int): Future<int> {
    let c = new AbortController();
    await Task.sleep(n, c.signal);
    return n + 40;
  }
  async run() {
    let limit = 3;
    let value = await this.work(2).timeout(limit);
    return double(value);
  }
}"""


def board(d, ir):
    for opt in ("-O0", "-O2"):
        exe = d / "board"
        run(["clang", "--target=aarch64-none-elf", "-mstrict-align", opt, "-nostdlib",
             "-Wl,-T," + str(BOARD / "virt.ld"), BOARD / "start.S", ir,
             ROOT / "examples/async-clock/clock.c", "-o", exe], check=True)
        try:
            run(["qemu-system-aarch64", "-M", "virt", "-cpu", "cortex-a53", "-nographic",
                 "-monitor", "none", "-kernel", exe], capture_output=True, timeout=2, check=True)
        except TimeoutExpired as e:
            assert e.stdout == b"!", e.stdout
        else:
            raise AssertionError("expected wfe")


def check(sdk, d):
    compiler = sdk / "bin/naxus-compiler"
    main, ir, exe = d / "main.nx", d / "app.ll", d / "app"

    def compile_case(source, *options, reject=None):
        main.write_text(source)
        p = run([compiler, "compile", main, *options, "-o", ir], capture_output=True, text=True)
        if reject:
            assert p.returncode > 0 and reject in p.stdout + p.stderr, p
            return
        assert not p.returncode, (p, source)
        run(["llvm-as", ir, "-o", os.devnull], check=True)

    check_timer_cases(d, compile_case, ir, True)
    clock = ("--entry", "baremetal", "--async-driver", "clock")
    for source, value, elapsed in ((OVERLAP, 42, 40), (MIXED, 13, 4), (SAVED, 15, 5), (CHILD, 42, 2)):
        for driver in ("clock", "reactor"):
            flags = clock if driver == "clock" else ("--entry", "host")
            compile_case(source, *flags)
            for opt in (["-O0"], ["-O2"], ["-O1", "-fsanitize=address,undefined"]):
                run([clang_path(), "-Wno-override-module", *opt, ir, d / (driver + ".o"), "-o", exe], check=True)
                actual = check_output([exe], timeout=5, text=True)
                assert actual == f"0 {value} {elapsed}\n" * 3, (source, actual)
            if driver == "clock" and source == OVERLAP:
                board(d, ir)

    compile_case(MIXED.replace("if (a.ok)", "if (b.ok)"), *clock, reject="check result.ok")
    compile_case(OVERLAP, "--entry", "host", "--no-extern", reject="runtime required")
    compile_case(OVERLAP, "--entry", "baremetal", reject="runtime required")
    compile_case(OVERLAP, *clock, "--runtime", "none", reject="runtime required")
    # The clock requires external timer callbacks. Strict mode forbids them.
    assert run([compiler, "compile", main, *clock, "--no-extern", "-o", ir],
               capture_output=True).returncode == 2
    for body, diagnostic in (('await Task.writeTextAsync("out", "a");', "expected one task argument"),
                             ('let s = await Task.listenAsync("127.0.0.1", 0);', "expected one task argument"),
                             ("let f = Task.sleep(0).timeout(0); await f; await f;", "expected future")):
        compile_case("class App { async run() { " + body + " return 0.0; } }", *clock, reject=diagnostic)

    # Use the SDK's ordinary native link selection and real monotonic clock.
    main.write_text(OVERLAP.replace("timeout(50)", "timeout(5000)"))
    run([compiler, "build", main, sdk, d / "build"], check=True)
    assert run([d / "build/naxus"], timeout=6).returncode == 42
    # Race and allSettled share App.delay but call different signatures.
    main.write_text((ROOT / "examples/async-events/main.nx").read_text())
    run([compiler, "build", main, sdk, d / "events"], check=True)
    assert check_output([d / "events/naxus"], timeout=6, text=True).split() == ["1", "1", "5", "0", "1", "2"]
    print("self-hosted queued deadlines, overlap, native SDK and QEMU passed", flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        check(Path(sys.argv[1]).resolve(), Path(tmp))
