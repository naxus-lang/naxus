"""Execute Naxus-generated IR independently of the Stage 0 driver."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
STAGE0 = ROOT / "target/debug/naxus"
PROJECT = ROOT / "compiler"


def run(*args, status=0):
    p = subprocess.run(args, text=True, capture_output=True, timeout=30)
    assert p.returncode == status, (args, p.returncode, p.stdout, p.stderr)
    return p.stdout


def execute(binary, entry, tmp, name, status, stdout):
    ir = tmp / (name + ".ll")
    run(STAGE0, "check", entry)
    run(binary, "check", entry, ROOT / "packages")
    run(binary, "compile", entry, ROOT / "packages", ir)
    run("llvm-as", ir, "-o", "/dev/null")
    for level in ("-O0", "-O2"):
        exe = tmp / (name + level)
        run("clang", "-Wno-override-module", level, ir, "-o", exe)
        assert run(exe, status=status) == stdout
    return ir.read_text()


def check(binary, tmp):
    main = tmp / "main.nx"
    for index, (expr, code) in enumerate([("7.0", 7), ("2.0 + 3.0", 5), ("2.0 + (1.0 + 9.0)", 12)]):
        main.write_text("class App { run() { return " + expr + "; } }")
        ir = execute(binary, main, tmp, str(index), code, "")
        assert ir.count("fadd double") == expr.count("+")
    execute(binary, ROOT / "examples/main.nx", tmp, "original", 0, "naxus\n")
    main.write_text("import { Demo } from './demo.nx'; class App { constructor(private d: Demo) {} run() { return this.d.title(); } }")
    service = tmp / "demo.nx"
    service.write_text('class Demo { title(): string { return "言語"; } }')
    execute(binary, main, tmp, "injected", 0, "言語\n")
    service.write_text("class Demo { title(): double { return 3.0 + 6.0; } }")
    execute(binary, main, tmp, "numeric", 9, "")
    main.write_text("class App { run() { return unknown; } }")
    ir = tmp / "error.ll"
    for command in ("check", "compile"):
        output = [ir] if command == "compile" else []
        run(STAGE0, command, main, *(["-o", ir] if output else []), status=1)
        result = run(binary, command, main, ROOT / "packages", *output, status=1)
        assert result.splitlines() == [str(main), "1", "28", "undefined variable unknown"]
        assert not ir.exists()
    for source in ['class App { run() { return 1.0 + "x"; } }',
                   'class App { run(): double { return "x"; } }',
                   'class App { run() { return this.nope.title(); } }']:
        main.write_text(source)
        run(binary, "compile", main, ROOT / "packages", ir, status=1)
        assert not ir.exists()


if __name__ == "__main__":
    for profile in ("debug", "release"):
        with TemporaryDirectory() as tmp:
            check(PROJECT / "out" / profile / "naxus", Path(tmp).resolve())
        print(f"{profile}: llvm-as, native O0/O2, DI, diagnostics and no IR on failure passed")
