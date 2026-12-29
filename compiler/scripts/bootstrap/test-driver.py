"""Check the public development CLI without modifying the installed SDK."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from channel_close import check_channels
from package_syntax import check_package_syntax
from selection_cases import check_selection
from channel_cancellation import check_cancellation
from io_codecs import inspect as inspect_io, verify as verify_io_codecs
from worker_capture import check_capture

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
            assert ("-liconv" not in link and
                    (str(root / "lib" / ("libnaxus_host" + suffix)) in link) == (root == sdk)), link
            inspect_io(dest, run.stderr, (), root == sdk, release, case="copy")
            assert any(arg.endswith("/naxus_io_binary.c") for arg in link) == (root == source_sdk), link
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


def check_dependency_edit(exe, project, env):
    main = project / "src/main.nx"
    dep = main.with_name("greeting-service.nx")
    cache = project / ".naxus/cache/self"
    binary = project / "out/debug/demo"
    original = main.read_bytes()
    before = dep.read_text()
    assert before.count("Hello, Naxus!") == 1
    dep.write_text(before.replace("Hello, Naxus!", "Hello, SDK!"))

    def build_and_run():
        build = subprocess.run([exe, "build", "--timings"], cwd=project, env=env,
                               capture_output=True, timeout=120)
        assert build.returncode == 0 and b"IR cache miss" in build.stdout.splitlines(), build
        output = re.sub(rb"^(?:timing \w+|elapsed) ns \d+\n", b"", build.stdout, flags=re.M)
        app = subprocess.run([binary], cwd=project, env=env, capture_output=True, timeout=10)
        assert (app.returncode, app.stdout, app.stderr) == (0, b"Hello, SDK!\n", b""), app
        assert main.read_bytes() == original
        return output, build.stderr

    edited = build_and_run()
    saved = project.parent / "edited"
    saved.mkdir()
    (project / "out").rename(saved / "out")
    cache.rename(saved / "self")
    clean = build_and_run()
    assert edited == clean, (edited, clean)
    assert (saved / "self/main.ll").read_bytes() == (cache / "main.ll").read_bytes()
    assert (saved / "out/debug/demo").read_bytes() == binary.read_bytes()


def check_slice_impact(call, tmp):
    call("new", "slices", cwd=tmp)
    project = tmp / "slices"
    src = project / "src"
    for folder in ("orders", "reports", "shared", "regional"):
        (src / folder).mkdir()
    main = src / "main.nx"
    orders = src / "orders/orders.nx"
    price = src / "orders/price.nx"
    reports = src / "reports/reports.nx"
    rate = src / "shared/rate.nx"
    main.write_text("""import { Orders } from './orders/orders.nx';
import { Reports } from './reports/reports.nx';
class App {
  constructor(private orders: Orders, private reports: Reports) {}
  run() { console.log(this.orders.total() + this.reports.total()); return 0.0; }
}""")
    orders.write_text("""import { Price } from './price.nx';
class Orders {
  constructor(private price: Price) {}
  total(): int { return this.price.amount() + 10; }
}""")
    price.write_text("""import { Rate } from '../shared/rate.nx';
class Price {
  constructor(private rate: Rate) {}
  amount(): int { return this.rate.value() + 1; }
}""")
    reports.write_text("""import { Rate } from '@app/shared/rate';
class Reports {
  constructor(private rate: Rate) {}
  total(): int { return this.rate.value() + this.rate.twice(10); }
}""")
    rate.write_text("""class Rate {
  value(): int { return 2; }
  twice(x: int): int { let y = x * 2; return y % 99; }
  longBody(x: int): int { return x + 1 + 2 + 3 + 4 + 5 + 6 + 7 + 8 + 9 + 10 + 11 + 12; }
}""")
    binary = project / "out/debug/slices"
    cache = project / ".naxus/cache/self"
    image = cache / "syntax"
    semantic = cache / "semantic"

    def build(answer, *expected, reused=0, hit=False, receivers=0):
        output = call("build", "--explain-cache", cwd=project)
        assert f"syntax reused {reused} parsed {5 - reused}" in output.splitlines(), output
        assert f"semantic receivers reused {receivers} stored 4" in output.splitlines(), output
        lines = [line for line in output.splitlines() if line.startswith("impact ")]
        assert sorted(lines) == sorted("impact " + item for item in expected), output
        assert ("IR cache hit" if hit else "IR cache miss") in output, output
        app = subprocess.run([binary], cwd=project, capture_output=True, timeout=10)
        assert (app.returncode, app.stdout, app.stderr) == (0, f"{answer}\n".encode(), b""), app
        return (cache / "main.ll").read_bytes(), binary.read_bytes()

    def compare(answer, *expected, receivers=0):
        edited = build(answer, *expected, reused=4, receivers=receivers)
        call("clean", cwd=project)
        assert not binary.exists() and not (cache / "key").exists() and not image.exists()
        assert not semantic.exists()
        assert edited == build(answer, "full")

    build(35, "full")
    inodes = image.stat().st_ino, semantic.stat().st_ino
    build(35, "none", reused=5, hit=True, receivers=4)
    assert inodes == (image.stat().st_ino, semantic.stat().st_ino)
    # Shift later operands by changing the number of checked instructions.
    price.write_text(price.read_text().replace("+ 1;", "+ 2 + 3;"))
    compare(39, f"changed {price}", f"dependent {orders}", f"dependent {main}", receivers=2)
    # Both import spellings refer to one file. The diamond reaches App once.
    rate.write_text(rate.read_text().replace("return 2", "return 7"))
    compare(49, f"changed {rate}", f"dependent {price}", f"dependent {orders}",
            f"dependent {reports}", f"dependent {main}")
    # Retarget the import without changing any source text.
    regional = price.rename(src / "regional/price.nx")
    price.symlink_to(regional)
    compare(49, f"added {regional}", "removed 1", f"changed {orders}", f"dependent {main}", receivers=2)
    # Loading Reports first renumbers the other files without editing them.
    lines = main.read_text().splitlines()
    lines[0], lines[1] = lines[1], lines[0]
    main.write_text("\n".join(lines))
    compare(49, f"changed {main}", receivers=4)
    previous = rate.read_text()
    saved = image.read_bytes()
    checked = semantic.read_bytes()
    for bad in (previous.replace("return 7", "return missing"),
                previous.replace("value()", "value(arg: int)")):
        rate.write_text(bad)
        error = call("build", "--explain-cache", cwd=project, success=False)
        assert image.read_bytes() == saved and semantic.read_bytes() == checked
        outside = tmp / "slices-cache"
        cache.rename(outside)
        assert call("build", "--explain-cache", cwd=project, success=False) == error
        outside.rename(cache)
    rate.write_text(previous)
    build(49, "none", reused=5, hit=True, receivers=4)
    # Force a failed decode after a partial tree. No prefix may escape into
    # the retry, and the next invocation should see a complete image.
    broken = saved[:-1] + b"~"
    image.write_bytes(broken)
    (cache / ".syntax.naxus-sha256").write_text(sha256(broken).hexdigest())
    build(49, "none", reused=4, hit=True, receivers=4)
    assert image.read_bytes() == saved
    # A truncated record must discard the file-to-row mapping entirely.
    broken = checked[:-1]
    semantic.write_bytes(broken)
    (cache / ".semantic.naxus-sha256").write_text(sha256(broken).hexdigest())
    build(49, "none", reused=5, hit=True, receivers=0)
    assert semantic.read_bytes() == checked
    # Reject a partial receiver at its final instruction. Force fresh IR
    # emission so a whole-program hit cannot conceal leaked instructions.
    rows = checked.splitlines(keepends=True)
    slot = next(i for i, row in enumerate(rows) if b":method:" in row)
    rows[slot] = rows[slot][:-2] + b"!\n"
    broken = b"".join(rows)
    assert broken != checked
    semantic.write_bytes(broken)
    (cache / ".semantic.naxus-sha256").write_text(sha256(broken).hexdigest())
    main.write_text(main.read_text() + "\n// rebuild")
    edited = build(49, f"changed {main}", reused=4, receivers=3)
    assert semantic.read_bytes().splitlines()[1:] == checked.splitlines()[1:]
    call("clean", cwd=project)
    assert edited == build(49, "full")
    release = call("build", "--release", "--explain-cache", cwd=project)
    assert "impact full" in release and "syntax reused 5 parsed 0" in release, release
    assert "semantic receivers reused 0 stored 4" in release, release
    # A predicate crosses two service boundaries. Force emission on
    # restored instructions, including a chain of differently typed arguments.
    rate.write_text(previous.replace("  twice(", """  accepts(enabled: boolean, n: int): boolean {
    let small = n <= 10;
    return enabled == small;
  }
  twice("""))
    reports.write_text(reports.read_text().replace("  total()", """  valid(): boolean { return this.rate.accepts(true, 10); }
  total()"""))
    main.write_text(main.read_text().replace("console.log(", "if (this.reports.valid()) { console.log(")
                    .replace("); return 0.0;", "); } return 0.0;"))
    build(49, "full", reused=2)
    main.write_text(main.read_text() + "\n// force emission")
    compare(49, f"changed {main}", receivers=4)
    # Changing the predicate must invalidate both callers.
    rate.write_text(rate.read_text().replace("n <= 10", "n < 10"))
    changed = call("build", "--explain-cache", cwd=project)
    assert "semantic receivers reused 0 stored 4" in changed, changed
    assert subprocess.check_output([binary], timeout=10) == b""
    main.write_text(main.read_text() + "\n// emit false branch")
    restored = call("build", "--explain-cache", cwd=project)
    assert "semantic receivers reused 4 stored 4" in restored, restored
    assert subprocess.check_output([binary], timeout=10) == b""
    product = (cache / "main.ll").read_bytes(), binary.read_bytes()
    call("clean", cwd=project)
    call("build", cwd=project)
    assert product == ((cache / "main.ll").read_bytes(), binary.read_bytes())
    # An unsupported string result excludes the entire receiver.
    reports.write_text(reports.read_text().replace("  total()", '  title(): string { return "report"; }\n  total()'))
    for _ in range(2):
        output = call("build", "--explain-cache", cwd=project)
        assert "semantic receivers reused 3 stored 3" in output.splitlines(), output
    semantic.write_bytes(b"user data")
    image.write_bytes(b"user data")
    call("build", cwd=project)
    call("clean", cwd=project, success=False)
    assert image.read_bytes() == b"user data" and semantic.read_bytes() == b"user data"
    print("slice-local, shared and retargeted imports matched clean IR and executables")


def check_compiled_hit(call, tmp):
    call("new", "warm", cwd=tmp)
    project = tmp / "warm"
    lib = project / "src/lib.nx"
    entry = project / "src/main.nx"
    dest = project / "warm.ll"
    lib.write_text('extern "C" function get_count(): CInt;')
    entry.write_text("""import { get_count } from './lib.nx';
class App { run() { console.log("ok"); return 0.0; } }""")

    def compile_ir(*flags, success=True, output=dest):
        return call("compile", entry, "--incremental", "--explain-cache", "--timings",
                    *flags, "-o", output, cwd=project, success=success)

    assert "IR cache miss" in compile_ir()
    expected = dest.read_bytes()
    dest.unlink()
    hit = compile_ir()
    assert "semantic skipped IR hit" in hit and "timing check ns" not in hit, hit
    assert "impact none" in hit and dest.read_bytes() == expected
    assert "syntax skipped inputs verified" in hit, hit
    # Graph validation and output restrictions still apply on a matching key.
    assert "extern disabled" in compile_ir("--no-extern", success=False)
    assert "timing check ns" in compile_ir("--di-stack")
    assert "runtime required" in compile_ir("--runtime", "none", success=False)
    alias = project / "alias.ll"
    alias.symlink_to(lib)
    compile_ir(output=alias, success=False)
    assert alias.is_symlink() and lib.read_text().startswith('extern "C"')
    # A valid ownership stamp alone cannot tie unrelated IR to this input.
    cache = project / ".naxus/cache/self"
    (cache / "main.ll").write_bytes(b"wrong module")
    (cache / ".main.ll.naxus-sha256").write_text(sha256(b"wrong module").hexdigest())
    repaired = compile_ir()
    assert "IR cache miss" in repaired and "timing check ns" in repaired, repaired
    assert (cache / "main.ll").read_bytes() == dest.read_bytes() == expected
    entry.write_text(entry.read_text().replace('return 0.0', 'return missing'))
    failure = compile_ir(success=False)
    assert "timing check ns" in failure and "IR cache hit" not in failure, failure
    assert dest.read_bytes() == expected
    # Directory imports must enumerate even an initially empty directory.
    folder = entry.parent / "features"
    folder.mkdir()
    entry.write_text("import * from './features'; class App { run() { return 0.0; } }")
    assert "IR cache miss" in compile_ir()
    assert "syntax skipped" not in compile_ir()
    (folder / "item.nx").write_text("class Item { value(): int { return 1; } }")
    assert "impact added" in compile_ir()
    # Equal lengths and restored mtimes are not sufficient proof of a hit.
    entry.write_text("""import { Item } from './features/item.nx';
class App {
  constructor(private item: Item) {}
  run() { console.log(this.item.value()); return 0.0; }
}""")
    compile_ir()
    assert "syntax skipped inputs verified" in compile_ir()
    first = dest.read_bytes()
    item = folder / "item.nx"
    st = item.stat()
    item.write_text(item.read_text().replace("return 1", "return 2"))
    os.utime(item, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert "IR cache miss" in compile_ir()
    assert first != dest.read_bytes()
    # Retarget a parent directory to an identical copy. The canonical
    # path changed and must go through the resolver before using the IR.
    alternate = folder.rename(project / "alternate")
    folder.symlink_to(alternate, target_is_directory=True)
    retarget = compile_ir()
    assert "impact added" in retarget and "IR cache miss" in retarget, retarget
    folder.unlink()
    alternate.rename(folder)
    compile_ir()
    proof = cache / "inputs"
    truncated = proof.read_bytes()[:-1]
    proof.write_bytes(truncated)
    (cache / ".inputs.naxus-sha256").write_text(sha256(truncated).hexdigest())
    assert "syntax skipped" not in compile_ir()
    call("clean", cwd=project)
    assert not proof.exists()
    print("verified IR, direct inputs, symlinks, directory imports and output protection passed")


def check_native_hit(call, tmp):
    call("new", "reuse", cwd=tmp)
    project = tmp / "reuse"
    cache = project / ".naxus/cache/self"
    binary = project / "out/debug/reuse"
    source = project / "src/greeting-service.nx"

    def explain(*args):
        return call(*args, "--explain-cache", cwd=project)

    assert "executable cache miss" in explain("build")
    original = binary.read_bytes()
    inode = binary.stat().st_ino
    hit = explain("run")
    assert "Hello, Naxus!" in hit, hit
    receipt = cache / "native-debug"
    if receipt.exists():
        assert "executable cache hit" in hit and binary.stat().st_ino == inode, hit
        source.write_text(source.read_text() + "\n// unchanged code")
        comment = explain("build")
        assert "IR cache miss" in comment and "executable cache hit" in comment, comment
        assert binary.stat().st_ino == inode
        # A valid ownership stamp does not establish that this is the
        # program linked for the current inputs. Never run this substitute.
        binary.write_bytes(b"other")
        binary.with_name(".reuse.naxus-sha256").write_text(sha256(b"other").hexdigest())
        assert "executable cache miss" in explain("build")
        assert binary.read_bytes() == original
        binary.chmod(0o644)
        assert "executable cache miss" in explain("build")
        assert os.access(binary, os.X_OK)
    else:
        assert "executable cache miss" in hit, hit
    assert "executable cache miss" in explain("build", "--release")
    source.write_text(source.read_text().replace("Hello, Naxus!", "Hello, World!"))
    result = explain("run")
    assert "executable cache miss" in result and "Hello, World!" in result, result
    prior = binary.read_bytes()
    call("clean", cwd=project)
    assert not receipt.exists() and not (cache / "native-release").exists()
    call("build", cwd=project)
    assert binary.read_bytes() == prior
    print("native cache, profile isolation, clean rebuild and execution passed")


def check_packages(call, tmp, sdk):
    project = tmp / "package-app"
    feature = project / "src/features/books"
    feature.mkdir(parents=True)
    store = project / ".naxus/packages"
    manifest = project / "naxus.toml"
    lock = project / "naxus.lock"
    main = project / "src/main.nx"
    main.write_text("""import { Books } from './features/books/books.nx';
class App { constructor(private books: Books) {} run() { return this.books.text(); } }""")
    books = feature / "books.nx"
    books.write_text("""import { Title } from '@demo/books/title';
class Books { constructor(private title: Title) {} text(): string { return this.title.text(); } }""")
    base = 'name="demo"\nversion="1"\n[dependencies]\n"@demo/books"="^1.2.3"\n'
    manifest.write_text(base + '[dev-dependencies]\nhelper="1"\n')

    def cli(*args, success=True):
        return call(*args, cwd=project, success=success)

    def package(name, version, unit, source, deps=""):
        folder = store / name / version
        (folder / "src").mkdir(parents=True)
        (folder / "naxus.toml").write_text(
            f'name="{name.split("/")[-1]}"\nversion="{version}"\n' + deps)
        file = folder / "src" / (unit + ".nx")
        file.write_text(source)
        return file

    def edition(version, title):
        return package("titles", version, "label",
                       f'class Label {{ text(): string {{ return "{title}"; }} }}')

    valid = manifest.read_text()
    manifest.write_text(valid.replace("^1.2.3", "not-a-version"))
    assert "invalid naxus.toml" in cli("check", success=False)
    manifest.write_text(valid)
    # Manifest-only operations preserve comments, CRLF, quoted keys and other tables.
    original = ('name="demo"\r\nversion="1"\r\n# 日本語\r\n[dependencies] # table\r\n'
                "'keep'='1' # keep\r\n[paths]\r\nlocal='src'").encode()
    manifest.write_bytes(original)
    cli("add", "@demo/books", "~1.2.0")
    edited = manifest.read_bytes()
    assert b'"@demo/books" = "~1.2.0"\r\n' in edited
    for args in (("add", "@demo/books", "1"), ("add", "@demo/books", "1", "--dev"),
                 ("add", "local", "1"), ("add", "foo", "1\nbar=2"),
                 ("add", "foo", "bad"), ("remove", "keep", "--dev"),
                 ("add", "@naxus/io", "1"), ("add", "foo", "1", "--unknown")):
        cli(*args, success=False)
        assert manifest.read_bytes() == edited
    cli("remove", "@demo/books")
    assert manifest.read_bytes() == original
    cli("add", "helper", "=1.0.0", "--dev")
    assert b'[dev-dependencies]\r\n"helper" = "=1.0.0"\r\n' in manifest.read_bytes()
    cli("remove", "helper", "--dev")
    cli("remove", "keep")
    assert b"'keep'" not in manifest.read_bytes()
    assert not lock.exists()
    manifest.write_text(valid)
    assert "@demo/books" in cli("check", success=False)
    assert "@demo/books" in cli("install", success=False)
    assert not lock.exists()
    package("@demo/books", "1.2.3", "title", """import { Label } from 'titles/label';
class Title { constructor(private label: Label) {} text(): string { return this.label.text(); } }""",
            '[dependencies]\ntitles="<2.0.0"\n[dev-dependencies]\nunused="3"\n')
    helper = package("helper", "1.0.0", "helper", "class Helper { value(): int { return 7; } }")
    payload = bytes(range(256)) * 21
    edition("1.9.0", "first").with_name("icon.bin").write_bytes(payload)
    edition("2.0.0", "unused")
    assert "titles - -> 1.9.0" in cli("outdated")
    assert not lock.exists()
    cli("install")
    saved = lock.read_bytes()
    assert b"titles 1.9.0 " in saved and b"unused" not in saved
    test = feature / "books.test.nx"
    test.write_text("""import { Test, Expect } from '@naxus/test';
import { Helper } from 'helper/helper';
class BooksTest {
  constructor(private helper: Helper) {}
  @Test("dev dependency")
  value() { Expect.equal(this.helper.value(), 7); }
}""")
    assert "1 passed" in cli("test")
    helper.rename(helper.with_suffix(".bak"))
    cli("check")
    assert "helper 1.0.0" in cli("test", success=False)
    helper.with_suffix(".bak").rename(helper)
    # Restore from an explicit source without a cache, including binary assets.
    mirror = tmp / "offline mirror"
    store.rename(mirror)
    blocked = store / "titles/1.9.0"
    blocked.parent.mkdir(parents=True)
    blocked.write_bytes(b"keep")
    cli("install", "--from", mirror, success=False)
    assert blocked.read_bytes() == b"keep" and lock.read_bytes() == saved
    assert (store / "@demo/books/1.2.3/naxus.toml").is_file()
    blocked.unlink()
    cli("install", "--from", mirror)
    assert lock.read_bytes() == saved
    assert (store / "titles/1.9.0/src/icon.bin").read_bytes() == payload
    assert not (store / "titles/2.0.0").exists()
    cli("check")
    cli("install", "--from", mirror)
    asset = store / "titles/1.9.0/src/icon.bin"
    asset.write_bytes(b"local change")
    cli("install", "--from", mirror, success=False)
    assert asset.read_bytes() == b"local change" and lock.read_bytes() == saved
    asset.write_bytes(payload)
    (mirror / "titles/1.9.0/src/icon.bin").write_bytes(b"bad")
    assert "package mismatch titles" in cli("install", "--from", mirror, success=False)
    assert lock.read_bytes() == saved
    original = books.read_text()
    for spec in ("titles/label", "helper/helper"):
        books.write_text(original.replace("@demo/books/title", spec))
        assert "invalid" in cli("check", success=False)
    books.write_text(original)
    output = project / "app.ll"
    compile_ir = ("compile", main, "--incremental", "--explain-cache", "-o", output)
    cli(*compile_ir)
    assert "syntax skipped inputs verified" in cli(*compile_ir)
    assert not cli("outdated").strip()
    latest = edition("1.10.0", "second")
    assert cli("outdated").strip() == "titles 1.9.0 -> 1.10.0"
    assert lock.read_bytes() == saved
    cli("install")
    assert lock.read_bytes() == saved
    cli("build", "--release")
    exe = project / "out/release/demo"
    assert subprocess.check_output([exe]).strip() == b"first"
    cli("update")
    assert b"titles 1.10.0 " in lock.read_bytes()
    changed = cli(*compile_ir)
    assert "IR cache miss" in changed and "inputs verified" not in changed, changed
    cold = project / "clean.ll"
    cli("compile", main, "-o", cold)
    assert output.read_bytes() == cold.read_bytes()
    cli("build", "--release")
    assert subprocess.check_output([exe]).strip() == b"second"
    incremental = exe.read_bytes()
    cli("clean")
    (project / ".naxus/cache").rename(project / "old-cache")
    cli("build", "--release")
    assert incremental == exe.read_bytes()
    saved = lock.read_bytes()
    source = latest.read_text()
    latest.write_text(source + " ")
    assert "titles 1.10.0" in cli(*compile_ir, success=False)
    assert "titles 1.10.0" in cli("install", success=False)
    latest.write_text(source)
    latest.parent.parent.rename(store / "removed")
    assert "titles 1.10.0" in cli("check", success=False)
    diagnostics = cli("editor", main, "diagnostics", "0", success=False)
    assert "titles 1.10.0" in diagnostics
    standalone = subprocess.run([sdk / "bin/naxus-editor", "editor", main, "diagnostics", "0"],
                                cwd=project, capture_output=True, text=True, timeout=20)
    assert standalone.returncode == 1 and standalone.stdout == diagnostics, standalone
    assert lock.read_bytes() == saved
    (store / "removed").rename(latest.parent.parent)
    # A later edge excludes the highest candidate. Reconsider the earlier choice.
    manifest.write_text(base + 'extra="1"\n')
    extra = package("extra", "1.0.0", "extra", "class Extra {}",
                    '[dependencies]\nother="1"\n')
    package("other", "1.0.0", "other", "class Other {}", '[dependencies]\ntitles="1.9"\n')
    assert "titles 1.10.0 -> 1.9.0" in cli("outdated")
    cli("update")
    assert b"titles 1.9.0 " in lock.read_bytes()
    saved = lock.read_bytes()
    (extra.parent.parent / "naxus.toml").write_text(
        'name="extra"\nversion="1.0.0"\n[dependencies]\ntitles="2"\n')
    assert "package mismatch extra 1.0.0" in cli("update", success=False)
    assert lock.read_bytes() == saved
    package("extra", "2.0.0", "extra", "class Extra {}", '[dependencies]\ntitles="2"\n')
    manifest.write_text(base + 'extra="2"\n')
    assert "conflict" in cli("update", success=False)
    assert lock.read_bytes() == saved
    # Twelve independent binary choices lead to more than 4096 attempts.
    rules = 'name="demo"\nversion="1"\n[dependencies]\n'
    for i in range(12):
        rules += f'lib{i}="1"\n'
        for version in ("1.0.0", "1.0.1"):
            package(f"lib{i}", version, "item", "class Item {}")
    manifest.write_text(rules + 'absent="2"\n')
    assert "package search limit" in cli("update", success=False)
    assert lock.read_bytes() == saved
    print("offline packages, manifest edits, mirror restore, solver limits and cache invalidation passed", flush=True)


def check(sdk, tmp):
    exe = sdk / "bin/naxus"
    env = {**os.environ, "HOME": str(tmp), "TMPDIR": str(tmp)}
    env.pop("NAXUS_SDK", None)
    check_editor(sdk, tmp)
    check_archives(sdk, tmp)
    verify_io_codecs(tmp / "io-codecs", sdk, copy_checked=True)
    check_channels(sdk)
    check_cancellation(sdk)
    check_capture(sdk)
    project = tmp / "demo"

    def call(*args, cwd=project, success=True):
        p = subprocess.run([exe, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
        assert p.returncode >= 0 and (p.returncode == 0) == success, (args, p.returncode, p.stdout, p.stderr)
        return p.stdout

    assert "self-hosted" in call("--version", cwd=tmp)
    call("doctor", cwd=tmp)
    check_packages(call, tmp, sdk)
    check_slice_impact(call, tmp)
    check_package_syntax(sdk, tmp)
    check_compiled_hit(call, tmp)
    check_selection(sdk, tmp)
    check_native_hit(call, tmp)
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
    check_dependency_edit(exe, project, env)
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
    assert "Hello, Naxus!" in call("run", "--release")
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
    assert "missing lock" in call("check", success=False)
    manifest.write_text(base + "[build]\noptimization=1")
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
