"""End-to-end checks for the worker ABI, ownership diagnostics and runtime."""
from pathlib import Path
from subprocess import run, TimeoutExpired, check_output
from tempfile import TemporaryDirectory
import os
import re
import sys

from split_build import Builder, clang_path, runtime_links, ROOT
from standalone import build

compiler = ROOT / "target/debug/naxus"
examples = ROOT / "examples"
cases = {"atomic": (42, ""), "threads": (0, "100\n2\n30\n"),
         "parallel": (0, "167167000\n500\n3\n"), "thread-ownership": (0, "8\n2\n6\n5\n")}


def compile_ir(source, *args, reject=False):
    p = run([compiler, "compile", source, *args, "-o", ir], capture_output=True, text=True)
    if reject:
        assert p.returncode > 0 and "panicked" not in p.stderr, (source.read_text(), p)
        return
    assert not p.returncode, p.stderr
    run(["llvm-as", ir, "-o", os.devnull], check=True)


def link(*flags):
    global track
    track = "-fsanitize=address,undefined" in flags
    module = ir
    if track:
        # Count IR allocations and C runtime allocations in the same atomic
        # counter. Leave the original IR intact for the separate TSan build.
        module = d/"tracked.ll"
        module.write_text(re.sub(r"@(malloc|calloc|aligned_alloc|realloc|free)\(",
                                 r"@tracked_\1(", ir.read_text()))
        flags = (*flags, "-DNX_TRACK_THREADS", "-include", ROOT/"scripts/track-alloc.h",
                 ROOT/"scripts/track-alloc.c")
    run([clang_path(), module, *runtime_links([ir]), *flags, "-o", exe], check=True)


def check(expected):
    p = run([exe], capture_output=True, timeout=8, text=True)
    assert "Sanitizer" not in p.stderr and "runtime error:" not in p.stderr, p
    if track:
        assert "live=0\n" in p.stderr, p
    if expected is None:
        assert p.returncode > 0, p
    else:
        assert (p.returncode, p.stdout) == expected, p


def fixture(body):
    app.write_text("import { Point } from './point.nx';\nclass App { run() { " + body + " return 0.0; } }")
    return app


with TemporaryDirectory() as tmp:
    d = Path(tmp)
    ir, exe, app = d/"app.ll", d/"app", d/"main.nx"
    (d/"point.nx").write_bytes((examples/"thread-ownership/point.nx").read_bytes())
    builder = Builder(compiler, d/"cache")
    for name, expected in cases.items():
        track = False
        source = examples/name/"main.nx"
        compile_ir(source)
        if name == "atomic":
            assert not runtime_links([ir])
            for pattern in ["atomicrmw add", "monotonic", "cmpxchg", "acq_rel acquire", "store atomic", "load atomic"]:
                assert pattern in ir.read_text(), pattern
        else:
            compile_ir(source, "--runtime", "none", reject=True)
            compile_ir(source)
        for opt in ["-O0", "-O2"]:
            link(opt)
            undefined = check_output(["nm", "-u", exe])
            if name == "atomic":
                assert b"pthread" not in undefined
            if sys.platform == "darwin":
                deps = check_output(["otool", "-L", exe])
                assert b"libpthread" not in deps or name != "atomic"
            for _ in range(10):
                check(expected)
            if name == "atomic":
                elf = d/"virt.elf"
                build(compiler, source, elf, "baremetal", opt, ["--runtime", "none", "--no-extern"])
                try:
                    run(["qemu-system-aarch64", "-M", "virt", "-cpu", "cortex-a53", "-nographic",
                         "-monitor", "none", "-kernel", elf], capture_output=True, timeout=2, check=True)
                except TimeoutExpired as e:
                    assert e.stdout == b"!", e.stdout
                else:
                    raise AssertionError("expected wfe")
        for thin in [False, True]:
            builder.build(source, exe, None, direct=True, thinlto=thin, opt="-O2", cache_runtime=True)
            check(expected)
        if name != "atomic":
            link("-O1", "-fsanitize=address,undefined")
            check(expected)
            if "--tsan" in sys.argv:
                ir.write_text(ir.read_text().replace(") {\n", ") sanitize_thread {\n"))
                link("-O1", "-fsanitize=thread")
                check(expected)
        print(name, "passed", flush=True)

    atomic = "let a = new Atomic<int>(0); "
    arr = "let a = [1,2]; "
    for body in [
        atomic+"a.load(MemoryOrder.Release);", atomic+"a.store(1, MemoryOrder.Acquire);",
        atomic+"a.compareExchange(1,2,MemoryOrder.Relaxed,MemoryOrder.Acquire);",
        atomic+"let b = a;", atomic+"a.fetchAdd(true);",
        "Thread.scope(s => { let h = s.spawn(() => 1); h.join(); h.join(); });",
        "Thread.scope(s => { s.spawn(() => this.run()); });",
        "Thread.scope(s => { let h = s.spawn(() => 1); let b = h; });",
        arr+"Thread.scope(s => { s.spawn(() => a[0]); a[0] = 4; });",
        arr+"Thread.scope(s => { s.spawn(() => a[0]); s.spawnMut(a, p => { p[0]=2; }); });",
        arr+"Thread.scope(s => { s.spawnMut(a, p => { p[0]=2; }); console.log(a[0]); });",
        arr+"Thread.scope(s => { s.spawnOwned(a, p => p[0]); }); console.log(a[1]);",
        arr+"Thread.scope(s => { s.spawn(() => a); });",
        arr+"a.parallelSum(v => { v=1; return v; });",
        arr+"a.parallelForEach(v => { v=a[0]; });",
        "let m = new Mutex<int>(1); m.withLock(v => m.withLock(x => x));",
        "let q = new Channel<int>(1); Parallel.invoke(() => q.receive());",
        "let n = 1; Thread.scope(s => { s.spawn(() => { n=2; }); });",
    ]:
        compile_ir(fixture(body), reject=True)
    for kind in ["i32", "u32", "i64", "u64"]:
        compile_ir(fixture(f"let a=new Atomic<{kind}>({kind}(1)); a.fetchAdd({kind}(2));"))
        assert ("align 4" if kind.endswith("32") else "align 8") in next(
            line for line in ir.read_text().splitlines() if "atomicrmw" in line)
    for body, output in [
        ("let a=[1,2]; Thread.scope(s => { let h=s.spawnMut(a, v => { v[0]=3; }); h.join(); console.log(a[0]); });", "3\n"),
        ("let q=new Channel<int>(2); q.send(3); q.send(7); q.close(); console.log(q.receive()); console.log(q.receive());", "3\n7\n"),
        ("let v=1; Thread.scope(s => { let h=s.spawn(() => v); v=2; console.log(h.join()); });", "1\n"),
        ("let x=new List<int> {}; x.add(3); x.add(1); let m=x.parallelMap(v => v+1); console.log(m[0]); console.log(m[1]);", "4\n2\n"),
    ]:
        compile_ir(fixture(body))
        link("-O1", "-fsanitize=address,undefined")
        check((0, output))
    fail = "throw new Point { x: 1, y: 2 };"
    for body in [
        "let a=new List<int> {}; a.add(1); Thread.scope(s => { s.spawnOwned(a, x => { x.add(2); "+fail+" }); });",
        "let size=0; let jobs=new ThreadPool(size);",
        "let size=0; let ch=new Channel<int>(size);",
        "Thread.scope(s => { s.spawn(() => { "+fail+" }); s.spawn(() => { "+fail+" }); });",
        "let m = new Mutex<int>(0); m.withLock(v => { "+fail+" });",
        "let q = new Channel<int>(1); q.close(); q.receive();",
        "let q = new Channel<int>(1); Thread.scope(s => { s.spawn(() => q.receive()); "+fail+" });",
        "let q = new Channel<int>(1); Thread.scope(s => { s.spawn(() => q.receive()); s.spawn(() => { "+fail+" }); });",
        "Parallel.invoke(() => { "+fail+" }, () => { "+fail+" });",
    ]:
        compile_ir(fixture(body))
        link("-O1", "-fsanitize=address,undefined")
        check(None)
    compile_ir(examples/"threads/main.nx")
    link("-DNX_TEST_FAIL_SECOND", "-fsanitize=address,undefined")
    check(None)
    assert "OutOfMemoryError" not in run([exe], capture_output=True, text=True, timeout=8).stderr
    compile_ir(fixture("Thread.scope(s => { s.spawn(() => 1); if (true) { return 42.0; } });"))
    link("-O2")
    check((42, ""))
    print("M21 negative cases, unwind and injected failure passed")
