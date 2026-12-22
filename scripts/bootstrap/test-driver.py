"""Check the public development CLI without modifying the installed SDK."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]


def check_overlay_recovery(binary, folder, env):
    main = folder / "main.nx"
    target = folder / "item.nx"
    saved = target.read_text()
    overlay = folder / "overlay"
    valid = overlay.read_text()

    def diagnostics(content):
        overlay.write_text(content)
        run = subprocess.run([binary, "editor", main, "diagnostics", "0", target, overlay],
                             env=env, cwd=folder, capture_output=True, text=True, timeout=20)
        assert target.read_text() == saved
        return run.returncode, run.stdout, run.stderr

    before = diagnostics(valid)
    assert before[0] == 0, before
    broken = diagnostics('class Item { text(): string { return missing; } }')
    assert broken[0] == 1 and "missing" in broken[1] and str(target) in broken[1], broken
    assert diagnostics(valid) == before


def check_editor(sdk, tmp):
    folder = tmp / "editor"
    folder.mkdir()
    main = folder / "main.nx"
    target = folder / "item.nx"
    target.write_text('class Item { text(): string { return "ok"; } }')
    text = ("import { Item } from './item.nx';\n"
            "class App { constructor(private item: Item) {}\n"
            'run() { let name = "𠮷"; return this.item.text(); } }')
    main.write_text(text)
    overlay = folder / "overlay"
    overlay.write_text("\n" + target.read_text())
    env = os.environ.copy()
    env.pop("NAXUS_SDK", None)
    for mode, pos in (("inspect", text.index("text") + 1), ("complete", text.index("text")),
                      ("call", text.index("text(") + 5), ("diagnostics", 0)):
        outputs = []
        for binary in ("naxus", "naxus-editor"):
            run = subprocess.run([sdk / "bin" / binary, "editor", main, mode, str(pos), target, overlay],
                                 env=env, cwd=folder, capture_output=True, timeout=20)
            outputs.append((run.returncode, run.stdout, run.stderr))
        assert outputs[0] == outputs[1], (mode, outputs)
        if mode == "inspect":
            assert outputs[0][0] == 0 and str(target).encode() in outputs[0][1], outputs
    for binary in ("naxus", "naxus-editor"):
        check_overlay_recovery(sdk / "bin" / binary, folder, env)
    assert main.read_text() == text
    print("CLI and one-shot editor responses match with Unicode offsets and a dirty dependency")


def check_archives(sdk, tmp):
    slots = tmp / "thread-slots"
    subprocess.run(["/usr/bin/clang", "-std=c11", "-pthread", "-Wall", "-Wextra", "-Werror",
                    "-I", sdk / "runtime", Path(__file__).with_name("test-thread-slot.c"),
                    "-o", slots], check=True)
    subprocess.run([slots], timeout=10, check=True)
    source_sdk = tmp / "source-sdk"
    (source_sdk / "lib").mkdir(parents=True)
    for name in ("runtime", "packages", "lib/libnaxus_llvm.dylib"):
        (source_sdk / name).symlink_to(sdk / name)

    for example in ("async", "reactive-window"):
        source = ROOT / "examples" / example / "main.nx"
        expected = None
        for release in (False, True):
            dest = tmp / (example + ("-release" if release else "-debug"))
            args = [sdk / "bin/naxus", "build", source, sdk, dest]
            if release:
                args.append("--release")
            run = subprocess.run(args, check=True, text=True, capture_output=True, timeout=60,
                                 env={**os.environ, "NAXUS_BOOTSTRAP_TRACE": "1"})
            link = next(row.split("\t") for row in run.stderr.splitlines() if row.startswith("link\t"))
            suffix = ".a" if release else "_debug.a"
            for group in ("core", "tasks"):
                assert str(sdk / "lib" / ("libnaxus_" + group + suffix)) in link, link
            assert not any(arg.endswith((".c", ".S")) for arg in link), link
            out = subprocess.check_output([dest / "naxus"], timeout=10)
            assert out and (expected is None or expected == out), (example, out, expected)
            expected = out
            fallback = dest.with_name(dest.name + "-source")
            subprocess.run([*args[:3], source_sdk, fallback, *args[5:]], check=True, timeout=60)
            assert subprocess.check_output([fallback / "naxus"], timeout=10) == out
    # I/O uses the host archive, without pulling the compiler or task runtime
    # into the application. Compare file contents with a source-only SDK.
    packet = bytes(range(256)) * 23
    for release in (False, True):
        for root in (sdk, source_sdk):
            dest = tmp / f"io-{root.name}-{release}"
            args = [sdk / "bin/naxus", "build", ROOT / "examples/io/main.nx", root, dest]
            if release:
                args.append("--release")
            run = subprocess.run(args, check=True, text=True, capture_output=True, timeout=60,
                                 env={**os.environ, "NAXUS_BOOTSTRAP_TRACE": "1"})
            link = next(row.split("\t") for row in run.stderr.splitlines() if row.startswith("link\t"))
            suffix = ".a" if release else "_debug.a"
            assert ("-liconv" in link and
                    (str(root / "lib" / ("libnaxus_host" + suffix)) in link) == (root == sdk)), link
            assert any(arg.endswith("/naxus_io.c") for arg in link) == (root == source_sdk), link
            symbols = subprocess.check_output(["/usr/bin/nm", dest / "naxus"])
            assert b"_nx_bootstrap_" not in symbols and b"_nx_tasks_" not in symbols
            (dest / "packet.bin").write_bytes(packet)
            subprocess.run([dest / "naxus"], cwd=dest, timeout=10, check=True)
            assert (dest / "copy.bin").read_bytes() == packet
    print("Debug and Release host and task archives matched source-only builds")


def check_method_plans(call, tmp):
    # Two independent files have equal node indices but different signatures.
    # A call and an interior comparison must keep the ordered evaluator.
    project = tmp / "plans"
    src = project / "src"
    src.mkdir(parents=True)
    (project / "naxus.toml").write_text('name="plans"\nversion="1"\n')
    main = src / "main.nx"
    main.write_text("""import { Left } from './left.nx';
import { Right } from './right.nx';
class App {
  constructor(private a: Left, private b: Right) {}
  run() {
    if (this.a.positive(1)) { console.log(this.a.calc1(3), this.b.calc1(3), this.b.nested(1)); }
    return 0.0;
  }
}
""")
    for name, literal in (("Left", 1), ("Right", 2)):
        expr = "x" + f" + (x * {literal})" * 47
        methods = [f"calc{i}(x: int): int {{ return {expr}; }}" for i in range(48)]
        methods.extend([f"positive(x: int): boolean {{ return {expr} > 0; }}",
                        f"nested(x: int): int {{ return {expr} + this.calc1(x); }}",
                        f"compare(x: int): boolean {{ return ({expr} > 0) == true; }}"])
        (src / f"{name.lower()}.nx").write_text(
            f"class {name} {{\n" + "\n".join(methods) + "\n}\n")
    baseline = tmp / "ordered.ll"
    call("compile", main, "-o", baseline)
    for n in ("2", "4", "8", "64"):
        dest = tmp / f"methods-{n}.ll"
        report = call("compile", main, "--workers", n, "--timings", "-o", dest).splitlines()
        assert report[report.index("method jobs") + 1] == "102", report
        assert report[report.index("linear plans") + 1] == "98", report
        assert report[report.index("body plans") + 1] == "98", report
        assert report[report.index("IR methods") + 1] == "102", report
        assert dest.read_bytes() == baseline.read_bytes(), n
    for n in ("1", "4"):
        output = call("run", "--workers", n, "--release", cwd=project)
        assert output.splitlines() == ["144", "285", "190"], output
    left = src / "left.nx"
    text = left.read_text()
    left.write_text(text.replace("return x +", "return missing +", 1)
                        .replace("return x +", "return another +", 1))
    bad = tmp / "invalid-method.ll"
    message = call("compile", main, "-o", bad, success=False)
    assert "missing" in message and "another" not in message, message
    for n in ("2", "4", "8"):
        assert call("compile", main, "--workers", n, "-o", bad, success=False) == message
        assert not bad.exists()


def check_return_prefixes(call, tmp):
    # Only the final expression may enter the plan. Its local slots are
    # resolved after the prefix, including changes made in a nested block.
    project = tmp / "prefixes"
    src = project / "src"
    src.mkdir(parents=True)
    (project / "naxus.toml").write_text('name="prefixes"\nversion="1"\n')
    main = src / "main.nx"
    main.write_text("""import { Calc } from './calc.nx';
class App {
  constructor(private calc: Calc) {}
  run() {
    console.log(this.calc.f0(3), this.calc.f1(6), this.calc.f2(1));
    return 0.0;
  }
}
""")
    service = src / "calc.nx"
    prefix = "let y = x + 1; if (x > 5) { y = x; }"
    expr = "(y << 1)" + " + (x * 1)" * 47
    methods = [f"f{i}(x: int): int {{ {prefix} return {expr}; }}" for i in range(96)]
    # A non-integer slot forces the ordinary evaluator after planning.
    methods[2] = methods[2].replace("let y", 'let label = "ok"; let y')
    text = "class Calc {\n" + "\n".join(methods) + "\n}\n"
    service.write_text(text)
    reference = tmp / "prefix-1.ll"
    call("compile", main, "--workers", "1", "-o", reference)
    other = tmp / "prefix-4.ll"
    report = call("compile", main, "--workers", "4", "--timings", "-o", other).splitlines()
    assert report[report.index("method jobs") + 1] == "96", report
    assert report[report.index("linear plans") + 1] == "96", report
    assert report[report.index("body plans") + 1] == "0", report
    assert reference.read_bytes() == other.read_bytes()
    assert call("run", "--workers", "4", "--release", cwd=project).splitlines() == ["149", "294", "51"]
    for source, reason in ((text.replace("y << 1", "y << 64", 1), "shift count exceeds width"),
                           (text.replace("x + 1", "missing + 1", 1).replace("y << 1", "later << 1", 1), "missing")):
        service.write_text(source)
        bad = tmp / "bad-prefix.ll"
        msg = call("compile", main, "--workers", "1", "-o", bad, success=False)
        assert reason in msg and not bad.exists(), msg
        assert call("compile", main, "--workers", "4", "-o", bad, success=False) == msg
        assert not bad.exists()


def check_body_plans(call, tmp):
    # Below the batch threshold the same method uses the general evaluator.
    # Keep its output as an independent oracle for the first failing method.
    project = tmp / "bodies"
    src = project / "src"
    src.mkdir(parents=True)
    (project / "naxus.toml").write_text('name="bodies"\nversion="1"\n')
    main = src / "main.nx"
    main.write_text("""import { Calc } from './calc.nx';
class App {
  constructor(private calc: Calc) {}
  run() {
    console.log(this.calc.f0(1, 2), this.calc.f1(1, 2));
    return 0.0;
  }
}
""")
    service = src / "calc.nx"
    expr = "base + delta" + " + (a * b) + base + delta" * 28
    methods = []
    for i in range(96):
        args = "a: int, b: int" if i % 2 == 0 else "b: int, a: int"
        methods.append(f"f{i}({args}): int {{ let base = a + {i+1}; let delta = base * b; return {expr}; }}")

    def write(rows):
        service.write_text("class Calc {\n" + "\n".join(rows) + "\n}\n")

    write(methods)
    baseline = tmp / "bodies-1.ll"
    call("compile", main, "--workers", "1", "-o", baseline)
    for n in ("2", "4", "8"):
        dest = tmp / f"bodies-{n}.ll"
        report = call("compile", main, "--workers", n, "--timings", "-o", dest).splitlines()
        assert report[report.index("body plans") + 1] == "96", report
        # Four distinct names and 114 arithmetic operations after the first binding.
        assert int(report[report.index("operand steps") + 1]) == 96 * (4 + 114), report
        assert int(report[report.index("load records") + 1]) == 96 * 4, report
        assert dest.read_bytes() == baseline.read_bytes()
    for n in ("1", "4"):
        assert call("run", "--workers", n, "--release", cwd=project).splitlines() == ["230", "288"]
    # Computed shift counts need a private buffer. Ensure parameter slots,
    # both sides of the shift and local loads survive ordered publication.
    write([row.replace("base * b", "(base * b) << (3 - 2)") for row in methods])
    for n in ("1", "4"):
        dest = tmp / f"shift-{n}.ll"
        report = call("compile", main, "--workers", n, "--timings", "-o", dest).splitlines()
        if n == "4":
            assert report[report.index("body plans") + 1] == "96", report
            assert dest.read_bytes() == (tmp / "shift-1.ll").read_bytes()
        assert call("run", "--workers", n, "--release", cwd=project).splitlines() == ["346", "404"]

    # Keep the same spellings in different argument positions. Change the
    # number of skipped sequence nodes before the final arithmetic expression.
    varied = [row.replace("let base =", "let pad = b - a; let base =")
              .replace("base * b", "base * b + pad").replace("delta", "baseAdjustment")
              for row in methods]
    write(varied)
    for n in ("1", "4"):
        assert call("run", "--workers", n, "--release", cwd=project).splitlines() == ["259", "259"]

    # One key uses all 63 bits. Longer names sharing the packed prefix
    # must stay distinct from each other and from the short form.
    write([row.replace("let base =", "let abcdefghi = a; let abcdefghij = b; let abcdefghik = abcdefghi; let base =")
           .replace("base * b", "base * abcdefghij + abcdefghik - abcdefghi")
           for row in methods])
    for n in ("1", "4"):
        assert call("run", "--workers", n, "--release", cwd=project).splitlines() == ["230", "288"]

    report = call("compile", main, "--workers", "4", "--timings", "-o", tmp / "names.ll").splitlines()
    assert report[report.index("body plans") + 1] == "96", report

    # A call in a binding still permits a separate plan for the return expression.
    write([row.replace("let base = a +", "let base = this.identity(a) +") for row in methods]
          + ["identity(x: int): int { return x; }"])
    report = call("compile", main, "--workers", "4", "--timings", "-o", tmp / "caller.ll").splitlines()
    assert report[report.index("body plans") + 1] == "0", report
    assert report[report.index("linear plans") + 1] == "96", report

    bad = tmp / "bad-body.ll"
    for change, reason in (("delta + 1", "undefined variable delta"),
                           ("missing + other", "undefined variable missing"),
                           ("a << 64", "shift count exceeds width"),
                           ("(a << 64) + missing", "shift count exceeds width"),
                           ("missing + (a << 64)", "undefined variable missing")):
        first = methods[0].replace("a + 1", change)
        write([first, methods[1]])
        oracle = call("compile", main, "-o", bad, success=False)
        assert reason in oracle and not bad.exists(), oracle
        write([first, *methods[1:-1], methods[-1].replace("base * b", "later")])
        for n in ("1", "4", "8"):
            assert call("compile", main, "--workers", n, "-o", bad, success=False) == oracle
            assert not bad.exists()


def check_workers(call, tmp):
    # Many operators in one method should not create a thread pool.
    source = tmp / "operators" / "main.nx"
    source.parent.mkdir()
    prefix = 'class App { run() { console.log("日本語" + "abc"); let x = 7;\n' + (
        "x = ((x * 3 + 1) / 2 - 1) % 11; x = (x & 3) | (x ^ 5);\n"
        "if (x >= 2) { x = x + 1; } if (x > 3) { x = x - 1; }\n"
        "if (x <= 4) { x = 2; } if (x < 5) { x = 3; }\n"
        "if (x == 3) { x = 4; } if (x != 0) { x = 5; }\n"
    ) * 6
    source.write_text(prefix + "console.log(x); return 0.0; } }")
    baseline = tmp / "default.ll"
    call("compile", source, "-o", baseline)
    for n in ("1", "2", "4", "8"):
        dest = tmp / f"operators-{n}.ll"
        report = call("compile", source, "--workers", n, "--timings", "-o", dest).splitlines()
        if n == "1":
            assert "method jobs" not in report
        else:
            assert int(report[report.index("method jobs") + 1]) == 0
            assert report[report.index("worker limit") + 1] == n
        assert dest.read_bytes() == baseline.read_bytes(), n
    for n in ("0", "65", "abc"):
        call("check", source, "--workers", n, success=False)
    source.write_text(prefix + "x = (x + missing) * other; return 0.0; } }")
    bad = tmp / "rejected.ll"
    diagnostic = call("compile", source, "-o", bad, success=False)
    assert diagnostic.strip()
    for n in ("1", "4", "8"):
        assert call("compile", source, "--workers", n, "-o", bad, success=False) == diagnostic
        assert not bad.exists()

    # Pool slots belong to the callee. A second call needs fresh storage.
    project = tmp / "worker-method"
    src = project / "src"
    src.mkdir(parents=True)
    (project / "naxus.toml").write_text('name="probe"\nversion="1"\n')
    (src / "row.nx").write_text("struct Row { id: int; value: int; }\n")
    entry = src / "main.nx"
    program = """import { Row } from './row.nx';

class App {
  process(items: List<Row>): void {
    let pool = new ThreadPool(4);
    pool.forEach(items, row => {
      if (row.id > 63) { row.value = row.value + 1; }
    });
  }

  run() {
    let items = new List<Row> {};
    for (let i = 0; i < 128; i = i + 1) {
      items.add(new Row { id: i, value: 0 });
    }
    this.process(items);
    this.process(items);
    console.log(items[63].value, items[64].value, items[127].value);
    return 0.0;
  }
}
"""
    entry.write_text(program)
    for options in ([], ["--release"]):
        assert call("run", "--workers", "4", *options, cwd=project).splitlines() == ["0", "2", "2"]
    for invalid in ("return row.id;", "console.log(row.id);", "row.value = this.next();"):
        entry.write_text(program.replace("row.value = row.value + 1;", invalid))
        failure = call("check", cwd=project, success=False)
        assert "unsupported worker statement" in failure, failure

    # Each job updates only its own cursor. The input stays readable after join.
    scan = """import { Row } from './row.nx';

class App {
  run() {
    let items = new List<Row> {};
    let stream = new List<int> {};
    for (let i = 0; i < 128; i = i + 1) {
      stream.add(i);
      items.add(new Row { id: i, value: 0 });
    }
    let pool = new ThreadPool(4);
    pool.forEach(items, row => {
      for (; row.id < 128;) {
        if (stream[row.id] > 3) { row.value = row.value + stream[row.id]; }
        row.id = row.id + 1;
      }
    });
    console.log(items[0].value, items[127].value, stream[127]);
    return 0.0;
  }
}
"""
    entry.write_text(scan)
    for options in ([], ["--release"]):
        assert call("run", *options, cwd=project).splitlines() == ["8122", "127", "127"]
    for invalid in ("stream[row.id] = 1;", "let alias = stream;", "stream.add(1);"):
        entry.write_text(scan.replace("row.id = row.id + 1;", invalid))
        failure = call("check", cwd=project, success=False)
        assert "unsupported worker loop" in failure, failure


def check(sdk, tmp):
    exe = sdk / "bin/naxus"
    env = {**os.environ, "HOME": str(tmp), "TMPDIR": str(tmp)}
    env.pop("NAXUS_SDK", None)
    check_editor(sdk, tmp)
    check_archives(sdk, tmp)
    project = tmp / "demo"

    def call(*args, cwd=project, success=True):
        p = subprocess.run([exe, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
        assert p.returncode >= 0 and (p.returncode == 0) == success, (args, p.returncode, p.stdout, p.stderr)
        return p.stdout

    assert "self-hosted" in call("--version", cwd=tmp)
    call("doctor", cwd=tmp)
    call("new", "demo", cwd=tmp)
    call("new", "demo", cwd=tmp, success=False)
    call("new", "server", "--template", "http", cwd=tmp)
    call("build", cwd=tmp / "server")
    call("check")
    main = project / "src/main.nx"
    dep = main.with_name("greeting-service.nx")
    test = dep.with_name("greeting-service.test.nx")
    before = dep.read_text()
    assert "ctor → GreetingService" in call("graph", main)
    assert "IR cache miss" in call("build", "--timings")
    assert "IR cache hit" in call("run", "--timings", "--", "空 白", "x;y")
    assert "Hello, Naxus!" in call("run", "--release")
    dep.write_text(before.replace("Naxus!", "SDK!"))
    assert "IR cache miss" in call("build", "--timings")
    assert "Hello, SDK!" in call("run")
    binary = project / "out/debug/demo"
    stamp = binary.with_name(".demo.naxus-sha256")
    previous = binary.read_bytes()
    assert stamp.read_text() == sha256(previous).hexdigest()
    dep.write_text("class GreetingService { text() { return missing; } }")
    call("build", success=False)
    dep.write_text(before)
    bad = tmp / "invalid.o"
    bad.write_text("bad object")
    call("build", "--link", bad, success=False)
    assert binary.read_bytes() == previous
    assert stamp.read_text() == sha256(previous).hexdigest()
    assert "Hello, Naxus!" in call("run")
    rows = json.loads(call("test", "--all", "--jobs", "2", "--json", "--coverage"))
    assert len(rows) == 2 and all(r["status"] == "passed" for r in rows), rows
    assert "GreetingService.text" in (project / ".naxus/coverage/methods.txt").read_text()
    assert ET.fromstring(call("spec", "--list", "--junit")).attrib["tests"] == "1"
    assert json.loads(call("test", "--list", "--json", "absent")) == []
    orig = test.read_text()
    test.write_text(orig.replace("Hello, Naxus!", "incorrect"))
    assert json.loads(call("test", "--json", success=False))[0]["status"] == "failed"
    test.write_text(orig)
    call("test", "--jobs", "0", success=False)
    call("test", "--json", "--junit", success=False)
    binary.write_bytes(b"user data")
    call("clean", success=False)
    call("build", success=False)
    assert binary.read_bytes() == b"user data"
    binary.unlink()
    stamp.unlink()
    call("clean")
    assert not (project / "out/release/demo").exists()
    target = tmp / "outsider"
    target.mkdir()
    (project / "out/debug").rmdir()
    (project / "out/debug").symlink_to(target, target_is_directory=True)
    call("build", success=False)
    assert not list(target.iterdir())
    (project / "out/debug").unlink()
    manifest = project / "naxus.toml"
    text = manifest.read_text()
    manifest.write_text(text + '\n[build]\noutput = "../outsider"\n')
    call("build", success=False)
    assert not list(target.iterdir())
    base = "name='demo'\nversion='1'\n"
    for invalid in ("[project]", "[build.test]\noptimization=2", "[build]\noptimization=4",
                    "[build]\noutput='.naxus'", "[paths]\n'@naxus'='src'",
                    "[paths]\nfoo='src'\n[dependencies]\nfoo='1'",
                    "[dependencies]\nfoo='../src'", "[dependencies]\n'@naxus/http'='1'",
                    "[dependencies]\nfoo='1'\n[dev-dependencies]\nfoo='2'"):
        manifest.write_text(base + invalid)
        call("check", success=False)
    manifest.write_text(base + "[build]\noptimization=1\n[dependencies]\n'@owner/pkg'='1'")
    call("check")
    artifact = tmp / "cache.ll"
    invocation = ("compile", main, "--incremental", "--timings", "-o", artifact)
    assert "timing emit " not in call(*invocation)
    inode, saved = artifact.stat().st_ino, artifact.read_bytes()
    hit = call(*invocation)
    assert "cache hit" in hit and "timing emit " not in hit
    assert artifact.stat().st_ino == inode
    artifact.write_bytes(b"x" * len(saved))
    assert "cache hit" in call(*invocation) and artifact.read_bytes() == saved
    alias = tmp / "alias.ll"
    alias.symlink_to(dep)
    call("compile", main, "-o", alias, success=False)
    assert dep.read_text() == before and alias.is_symlink()
    manifest.write_text(text + '\n[build.release]\noutput = "custom"\noptimization = 1\n')
    main.write_text(main.read_text().replace("./greeting-service.nx", "@app/greeting-service"))
    call("build", "--release")
    assert (project / "custom/release/demo").is_file()
    call("clean")
    assert not (project / "custom/release/demo").exists()
    print("projects, output protection, aliases, profiles, cache, test, spec and coverage passed", flush=True)

    check_workers(call, tmp)
    check_method_plans(call, tmp)
    check_return_prefixes(call, tmp)
    check_body_plans(call, tmp)
    source = ROOT / "examples/layout/main.nx"
    layout = call("layout", source)
    assert "Row size=48 align=16 stride=48" in layout and "position @ 16" in layout
    serial = tmp / "serial.ll"
    parallel = tmp / "parallel.ll"
    assert "timing " not in call("compile", source, "-o", serial)
    timed = tmp / "timed.ll"
    report = call("compile", source, "--timings", "-o", timed)
    phases = [line.split() for line in report.splitlines() if line.startswith("timing ")]
    assert [row[1] for row in phases] == ["load", "check", "emit"], report
    assert all(len(row) == 4 and row[2] == "ns" and row[3].isdigit() for row in phases), report
    assert timed.read_bytes() == serial.read_bytes()
    call("compile", source, "--parse-jobs", "4", "-o", parallel)
    assert serial.read_bytes() == parallel.read_bytes()
    call("compile", source, "--parse-jobs", "0", "-o", parallel, success=False)
    call("compile", source, "--incremental", "--emit-units", "2", "-o", parallel, success=False)
    main.write_text("""import { GreetingService } from './greeting-service.nx';
class App {
  constructor(private greeting: GreetingService) {}
  run() { if (this.greeting.text() != "Hello, Naxus!") { return 1.0; } return 0.0; }
}""")
    dest = tmp / "units"
    for policy in ("hash", "di", "calls"):
        call("compile", main, "--emit-units", "3", "--partition", policy, "--parse-jobs", "2", "-o", dest)
        units = sorted(dest.glob("unit*.ll"))
        assert len(units) == 3
        assert (dest / ".naxus-units").read_text().splitlines()[1:] == [sha256(f.read_bytes()).hexdigest() for f in units]
        program = tmp / "program"
        subprocess.run(["/usr/bin/clang", "-Wno-override-module", *units, sdk / "runtime/naxus_rt.c",
                        "-o", program], check=True)
        subprocess.run([program], check=True, timeout=10)
    extra = dest / "unit42.ll"
    extra.write_text("unrelated")
    call("compile", main, "--emit-units", "2", "-o", dest)
    assert not units[2].exists() and extra.read_text() == "unrelated"
    units[2].write_text("private")
    call("compile", main, "--emit-units", "3", "-o", dest, success=False)
    assert units[2].read_text() == "private" and extra.read_text() == "unrelated"
    units[2].unlink()
    units[1].write_text("edited")
    call("compile", main, "--emit-units", "4", "-o", dest, success=False)
    assert units[1].read_text() == "edited"
    main.write_text("class App { run() { return 7.0; } }")
    harness = tmp / "host.c"
    harness.write_text("int naxus_run(double*);int main(void){double x=0;return naxus_run(0)!=-1||naxus_run(&x)||x!=7;}")
    for mode in ("host", "baremetal"):
        call("compile", main, "--entry", mode, "--runtime", "none", "--no-extern", "-o", serial)
        subprocess.run(["/usr/bin/clang", "-Wno-override-module", serial, harness, "-o", program], check=True)
        subprocess.run([program], check=True, timeout=10)
    assert not list(tmp.rglob(".naxus-stage-*"))
    print("layout, parallel parsing, split IR, linking, ownership and host/baremetal C calls passed")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="naxus-cli-") as folder:
        check(Path(sys.argv[1]).resolve(), Path(folder).resolve())
