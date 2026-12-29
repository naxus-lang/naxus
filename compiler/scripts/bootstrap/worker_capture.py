"""ADR 0072. Keep scalar inputs private to each spawn through the last join."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

if __package__:
    from . import channel_cancellation as observer
else:
    import channel_cancellation as observer


def source(body):
    return "class App {\n  run() {\n" + body + "\n    return 0.0;\n  }\n}\n"


def cases():
    yield "issue", source("""    let value = 42;
    Thread.scope(s => {
      let job = s.spawn(() => value);
      console.log(job.join());
    });"""), "42\n"
    yield "m21", source("let v=1; Thread.scope(s => { let h=s.spawn(() => v); v=2; console.log(h.join()); });"), "1\n"
    # No child can evaluate its return expression until both parent writes.
    yield "siblings", source("""
    let gate = new Channel<int>(3);
    let counter = new Atomic<int>(0);
    let value = 21;
    let flag = true;
    Thread.scope(s => {
      let a = s.spawn(() => { gate.receive(); counter.fetchAdd(1); return value + value; });
      let b = s.spawn(() => { gate.receive(); return flag; });
      value = 17;
      flag = false;
      let c = s.spawn(() => { gate.receive(); return value; });
      value = 99;
      gate.send(1);
      gate.send(1);
      gate.send(1);
      console.log(c.join());
      if (b.join()) { console.log(1); } else { console.log(0); }
      console.log(a.join());
    });
    console.log(value);
    if (flag) { console.log(1); } else { console.log(0); }
    console.log(counter.load());"""), "17\n1\n42\n99\n0\n1\n"
    yield "parameters", """class App {
  work(value: int): int {
    Thread.scope(s => {
      let offset = 2;
      let h = s.spawn(() => value + offset);
      offset = 0;
      console.log(h.join());
    });
    return value;
  }
  run() { console.log(this.work(40)); return 0.0; }
}""", "42\n40\n"
    yield "shadow", source("""
    let n = 7;
    let m = new Mutex<int>(35);
    Thread.scope(s => {
      let h = s.spawn(() => m.withLock(n => n) + n);
      n = 0;
      console.log(h.join());
    });
    console.log(n);"""), "42\n0\n"
    yield "shadow-only", source("""
    let n = 7;
    let p = &mut n;
    let m = new Mutex<int>(42);
    Thread.scope(s => {
      let h = s.spawn(() => m.withLock(n => n));
      console.log(h.join());
    });
    *p = 8;
    console.log(n);"""), "42\n8\n"
    yield "atomic", source("""
    let value = 42;
    let a = new Atomic<int>(0);
    Thread.scope(s => { s.spawn(() => { a.store(value); }); value = 0; });
    console.log(a.load());
    console.log(value);"""), "42\n0\n"
    yield "implicit", source("""
    let gate = new Channel<int>(1);
    let report = new Channel<int>(1);
    Thread.scope(s => {
      let input = 42;
      s.spawn(() => { gate.receive(); report.send(input); });
      input = 0;
      gate.send(1);
    });
    console.log(report.receive());"""), "42\n"
    # Exercise both sides of the i64 worker result ABI with exact comparisons.
    numbers = ["i32(-8)", "u8(255)", "u32(4294967295)", "u64(0x8000000000000001)",
               "i64(-4294967297)", "f32(1.5)", "0.125"]
    lines = ["let gate = new Channel<int>(1);"]
    for value in numbers:
        comparison = "double(job.join()) == 1.5" if value == "f32(1.5)" else f"job.join() == {value}"
        lines.append(f"""Thread.scope(s => {{
          let x = {value};
          let job = s.spawn(() => {{ gate.receive(); return x; }});
          x = x - x;
          gate.send(1);
          if ({comparison}) {{ console.log(1); }} else {{ console.log(0); }}
        }});""")
    yield "numbers", source("\n".join(lines)), "1\n" * len(numbers)
    yield "unused", source("""
    let number = 1;
    let flag = true;
    Thread.scope(s => { let job = s.spawn(() => 42); console.log(job.join()); });"""), "42\n"


def invalid():
    yield "let x = 1; Thread.scope(s => { s.spawn(() => { x = 2; }); });", "worker capture is read-only"
    yield "let b = true; Thread.scope(s => { s.spawn(() => { b = false; }); });", "worker capture is read-only"
    yield "let a = new Atomic<int>(0); Thread.scope(s => { s.spawn(() => a); });", "use atomic load"
    yield "let a = new Atomic<int>(0); Thread.scope(s => { s.spawn(() => { a = 1; }); });", "use atomic store"
    yield "let q = new Channel<int>(1); Thread.scope(s => { s.spawn(() => q); });", "unsupported worker result"
    yield "let xs = [0, 1]; Thread.scope(s => { s.spawn(() => { xs[0] = 1; }); });", "shared array is read-only"
    yield "let x = 1; let p = &mut x; Thread.scope(s => { s.spawn(() => x); }); *p = 2;", "conflicting borrow"
    yield "let x = 1; let p = &x; Thread.scope(s => { s.spawn(() => *p); });", "未定義の変数です: p"
    yield "let x = 1; Thread.scope(x => { x.spawn(() => x); });", "未定義の変数です: x"
    yield "let x = 1; Thread.scope(s => { let h=s.spawn(() => x); h.join(); h.join(); });", "移動済み"
    yield "let x = 1; Thread.scope(s => { for (; x < 2; x = x + 1) { s.spawn(() => x); } });", "directly inside"


def check_capture(sdk):
    cli = sdk / "bin/naxus"
    env = dict(os.environ, NAXUS_SDK=str(sdk))
    profiles = [("debug", []), ("release", ["--release"])]
    with TemporaryDirectory(prefix="worker-") as folder:
        root = Path(folder).resolve()

        def invoke(*args, status=0):
            result = subprocess.run(args, env=env, cwd=path, capture_output=True, text=True, timeout=20)
            assert result.returncode == status, (path.name, result)
            return result.stdout, result.stderr

        for name, text, output in cases():
            path = root / name
            path.mkdir()
            (path / "naxus.toml").write_text('name="app"\nversion="1"\nentry="main.nx"\ntarget="native"\n')
            (path / "main.nx").write_text(text)
            invoke(cli, "check", "main.nx")
            invoke(cli, "compile", "main.nx", "-o", "scalar.ll")
            ir = (path / "scalar.ll").read_text()
            if name == "unused":
                assert "%frame" not in ir and "%capture" not in ir
            if name == "siblings":
                assert ir.count(".value = load ") == 3
            if name == "shadow-only":
                assert ".value = load " not in ir
            for profile, flags in profiles:
                invoke(cli, "build", *flags)
                result = invoke(path / "out" / profile / "app")
                assert result == (output, ""), (name, profile, result)

        for i, (body, error) in enumerate(invalid()):
            path = root / f"bad-{i}"
            path.mkdir()
            (path / "naxus.toml").write_text('name="app"\nversion="1"\nentry="main.nx"\ntarget="native"\n')
            (path / "main.nx").write_text(source(body))
            for args in (["check", "main.nx"], ["compile", "main.nx", "-o", "bad.ll"], ["build"], ["build", "--release"]):
                diagnostic = "".join(invoke(cli, *args, status=1))
                assert error in diagnostic, (body, diagnostic)
            assert not (path / "bad.ll").exists() and not list(path.glob("out/*/app"))

        # Reuse the real cancellation observer to count joins and leaked
        # allocations, including startup failure after the first launch.
        (root / "point.nx").write_bytes((observer.ROOT / "examples/thread-ownership/point.nx").read_bytes())
        for opt in (0, 2):
            flags = observer.build_observer(sdk / "runtime", root, opt)
            early = """let n = 42; let q = new Channel<int>(1);
              Thread.scope(s => {
                s.spawn(() => { q.receive(); return n; });
                n = 0;
                if (true) { return 42.0; }
              });"""
            result = observer.execute(sdk, root, "early", "parent", early, flags)
            observer.verify("early", "parent", 1, 0, result)
            for join, expected in (("", 101), ("b.join();", 202)):
                body = """
                let n = 101;
                Thread.scope(s => {
                  let a = s.spawn(() => { throw new Point { x: n, y: n + 10 }; });
                  n = 202;
                  let b = s.spawn(() => { throw new Point { x: n, y: n + 10 }; });
                  n = 303;
                  %s
                });""" % join
                result = observer.execute(sdk, root, "capture", "reverse", body, flags)
                observer.verify("capture", "reverse", 2, expected, result)
            flags = observer.build_observer(sdk / "runtime", root, opt, fail_second=True)
            body = """let n = 42; let q = new Channel<int>(1);
              Thread.scope(s => {
                s.spawn(() => { q.receive(); return n; });
                n = 0;
                s.spawn(() => n);
              });"""
            result = observer.execute(sdk, root, "startup", "parent", body, flags)
            observer.verify("startup", "parent", 1, 2147483647, result)
    print(f"Worker capture: {len(list(cases()))} executions, {len(list(invalid()))} rejections, 4 observed exits per profile")


if __name__ == "__main__":
    check_capture(Path(sys.argv[1]).resolve())
