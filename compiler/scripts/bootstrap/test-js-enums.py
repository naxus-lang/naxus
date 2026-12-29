"""Check unit enum tags through the same public Native and JS SDK commands."""
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


FIXTURE = Path(__file__).with_name("fixtures") / "js-enums"
PROFILES = (("debug", ()), ("release", ("--release",)))
UPDATES = """import { Signal } from './signal.nx';
import { Reading } from './reading.nx';

class App {
  run() {
    let original = new Reading { phase: Signal.Stop, count: 12 };
    let copy = original;
    copy.phase = Signal.Go;
    if (original.phase == Signal.Stop) { console.log("saved"); }
    if (copy.phase == Signal.Go) { console.log(copy.count); }
    return 0.0;
  }
}
"""
SIMPLE = """import { Kind } from './kind.nx';

class App {
  run() {
    let k = Kind.Good;
    if (k == Kind.Good) { console.log("ok"); }
    return 0.0;
  }
}
"""


def verify(cli, work, target):
    shutil.copytree(FIXTURE, work)
    (work / "naxus.toml").write_text('name="probe"\nversion="1"\ntype="application"\n'
                                     f'entry="main.nx"\ntarget="{target}"\n')
    (work / "kind.nx").write_text("enum Kind { Good; Bad; }\n")
    entry = work / "main.nx"

    def run(*command, status=0):
        result = subprocess.run(command, cwd=work, capture_output=True, text=True, timeout=30)
        assert result.returncode == status, result
        return result.stdout + result.stderr

    def product(profile):
        return work / "out" / profile / ("main.mjs" if target == "js" else "probe")

    def exercise(source, expected):
        entry.write_text(source)
        run(cli, "check")
        for profile, flags in PROFILES:
            run(cli, "build", *flags)
            command = ["node", product(profile)] if target == "js" else [product(profile)]
            actual = run(*command)
            assert actual == expected, (target, profile, actual)

    def reject(source, diagnostic):
        entry.write_text(source)
        checked = run(cli, "check", status=1)
        assert diagnostic in checked, (source, checked)
        for profile, flags in PROFILES:
            prior = product(profile).read_bytes()
            assert run(cli, "build", *flags, status=1) == checked
            assert product(profile).read_bytes() == prior

    if target == "js":
        # A checked but unreachable enum method must not install code or helpers.
        entry_body = 'run() { console.log("ok"); return 0.0; }'
        exercise("class App { " + entry_body + " }", "ok\n")
        plain = [product(profile).read_bytes() for profile, _ in PROFILES]
        exercise("import { Kind } from './kind.nx';\n"
                 "class App { unused(value: Kind): Kind { return value; } " + entry_body + " }", "ok\n")
        assert [product(profile).read_bytes() for profile, _ in PROFILES] == plain

    exercise(SIMPLE, "ok\n")
    exercise((FIXTURE / "main.nx").read_text(), "changed\n17\ngo\nready\nstop\n")
    exercise(UPDATES, "saved\n12\n")
    print(target, "debug and release unit enum construction, calls and copies passed")

    def probe(expression, extra=""):
        return ("import { Kind } from './kind.nx';\n" + extra +
                "class App { run() { let x = " + expression + "; return 0.0; } }\n")

    reject(probe("Kind.Good == Signal.Stop", "import { Signal } from './signal.nx';\n"),
           "operand type mismatch")
    reject(probe("Kind.Good != 0"), "operand type mismatch")
    reject(probe("0 == Kind.Good"), "operand type mismatch")
    reject(probe("Kind.Good < Kind.Bad"), "unsupported expression <")
    reject(probe("Kind.Good(3)"), "unexpected payload")
    reject(probe("Kind.Absent"), "unknown variant")
    reject(probe("new List<Kind> {}"), "invalid list element")
    (work / "unsupported.nx").write_text("enum Unsupported { None; Many(int); }\n")
    reject(probe("Unsupported.Many(3)", "import { Unsupported } from './unsupported.nx';\n"),
           "unsupported enum payload Unsupported.Many")
    (work / "mixed.nx").write_text("enum Mixed { Empty; Data(string); }\n")
    mixed = "import { Mixed } from './mixed.nx';\n"
    reject(probe("Mixed.Empty == Mixed.Empty", mixed), "unsupported expression ==")
    reject(probe('Mixed.Data("left") != Mixed.Data("right")', mixed), "unsupported expression !=")
    if target == "js":
        for expr in ("Mixed.Empty", 'Mixed.Data("value")'):
            reject(probe(expr, mixed),
                   "NX2603 unsupported JS operation: payload:string (Mixed)")
    print(target, "invalid enum operations rejected without replacing either output")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp:
        for target in ("native", "js"):
            verify(sdk / "bin/naxus", Path(tmp).resolve() / target, target)
