"""Public test behavior, including failures, against a single installed CLI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

FIXTURES = Path(__file__).resolve().parents[1] / "compatibility/suites"


def check(exe, root):
    env = {**os.environ, "HOME": str(root), "TMPDIR": str(root)}
    env.pop("NAXUS_SDK", None)
    project = root / "demo"

    def call(*args, ok=True):
        result = subprocess.run([exe, *args], cwd=root if args[0] == "new" else project,
                                env=env, capture_output=True, text=True, timeout=30)
        assert result.returncode == (0 if ok else 1), result
        return result

    call("new", "demo")
    for file in FIXTURES.glob("*.nx"):
        shutil.copyfile(file, project / "src" / file.name)
    suite = project / "src/service.test.nx"
    original = suite.read_text()
    if "self-hosted" in call("--version").stdout:
        # Diagnostics must accept the same decorated constructor as discovery.
        call("editor", suite, "diagnostics", "0")
        overlay = root / "unsaved.nx"
        for invalid in (original.replace("@Mock()", "@Mock(12)"),
                        original.replace("@Mock()", "@Test()"),
                        original.replace("Mock, ", "")):
            overlay.write_text(invalid)
            result = call("editor", suite, "diagnostics", "0", suite, overlay, ok=False)
            assert "parse" in result.stdout.splitlines(), result
        assert suite.read_text() == original
        print("mock constructor diagnostics and unsaved invalid overlays passed")

    def run_case(contents, *args, ok=True):
        suite.write_text(contents)
        return call("test", "one", *args, ok=ok)

    summary = call("test", "--all").stdout
    assert "4 passed, 0 failed, 1 skipped" in summary, summary
    report = ET.fromstring(call("test", "--junit", "--all").stdout)
    assert report.get("skipped") == "1" and len(report.findall("testcase/skipped")) == 1
    # Reaching the final return changes Lines without changing Stmts.
    single = run_case(original.replace("this.service.find(1), 12", "this.service.find(0), 0")
                      .replace("times(1)", "times(0)"), "--coverage", "--junit")
    assert ET.fromstring(single.stdout).get("tests") == "1"
    row = next(line for line in single.stderr.splitlines() if "src/service.nx" in line)
    assert [cell.strip() for cell in row.split("│")][1:] == ["100%", "100%", "66.7%", "50%", ""], row
    mismatch = run_case(original.replace("times(1)", "times(2)"), "--junit", ok=False)
    assert "Mock.verify" in ET.fromstring(mismatch.stdout).find("testcase/failure").text, mismatch
    unexpected = run_case(original.replace("this.service.find(1)", "this.service.find(2)"), ok=False)
    assert "Unexpected mock call" in unexpected.stdout and "FAIL  src/service.test.nx" in unexpected.stdout
    run_case(original.replace("this.service.find(1)", "this.service.store"), ok=False)
    teardown = run_case(original.replace("this.n = 2", "this.n = 3"), "--json", ok=False)
    assert json.loads(teardown.stdout)[0]["status"] == "failed"
    deadline = original.replace("Test, Mock", "Test, Timeout, Mock").replace(
        "@Test() one() {", "@Test() @Timeout(40) one() { for (; true; ) {} ")
    timed_out = run_case(deadline, "--json", ok=False)
    assert "timeout" in timed_out.stdout.lower(), timed_out
    suite.write_text(original)
    assert json.loads(call("test", "--release", "--json", "two").stdout)[0]["status"] == "passed"
    print("hooks, async, skip, timeout, JUnit, branch coverage and mock failures passed")

    if "self-hosted" in call("--version").stdout:
        # Two identical method bodies still have separate coverage counters
        # and externally visible definitions in split compilation.
        for name in ("Left", "Right"):
            (project / "src" / (name.lower() + ".nx")).write_text(
                "class " + name + " { calc(n: int): int { return n + 5; } }")
        imports = "import { Left } from './left.nx';\nimport { Right } from './right.nx';\n"
        ctor = "  constructor(private a: Left, private b: Right) {}\n"
        (project / "src/left.test.nx").write_text(
            "import { Test, Expect } from '@naxus/test';\n" + imports + "class LeftTest {\n" + ctor
            + '  @Test("second receiver")\n  distinct() { Expect.equal(this.b.calc(4), 9); }\n}\n')
        result = call("test", "distinct", "--coverage", "--json")
        assert [case["status"] for case in json.loads(result.stdout)] == ["passed"]
        for name, expected in (("left", "0%"), ("right", "100%")):
            row = next(line for line in result.stderr.splitlines() if f"src/{name}.nx" in line)
            assert row.split("│")[1].strip() == expected, row
        (project / "src/main.nx").write_text(
            imports + "class App {\n" + ctor
            + "  run() { return double(this.a.calc(3) + this.b.calc(4)); }\n}\n")
        directory = project / "units"
        call("compile", "src/main.nx", "--emit-units", "2", "--partition", "calls", "-o", directory)
        ir = " ".join(path.read_text() for path in directory.glob("*.ll"))
        for name in ("Left", "Right"):
            assert ir.count(f"define i64 @{name}.calc") == 1
        print("identical service bodies retained independent coverage and split symbols")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="naxus-suites-") as folder:
        check(Path(sys.argv[1]).resolve(strict=True), Path(folder).resolve())
