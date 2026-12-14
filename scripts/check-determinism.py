"""Verify CLI phase reporting, diagnostics and IR across separate processes."""
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import sys

compiler = sys.argv[1] if len(sys.argv) > 1 else "target/debug/naxus"


def invoke(command, source, *, timed=False, output=None, stack=False, success=True):
    args = [compiler, command, source]
    if output:
        args.extend(["-o", output])
    if stack:
        args.append("--di-stack")
    if timed:
        args.append("--timings")
    result = run(args, capture_output=True, text=True)
    assert result.returncode == (0 if success else 1), (args, result)
    phases, messages = [], []
    for line in result.stderr.splitlines():
        if line.startswith("timing "):
            _, name, value, unit = line.split()
            assert value.isdigit() and unit == "us", line
            phases.append(name)
        else:
            messages.append(line)
    expected = ["load", "resolve", "check"]
    if command == "compile" and success:
        expected += ["emit", "write"]
    assert phases == (expected + ["total"] if timed else []), (args, phases)
    return result.stdout, messages


def compare(source, directory, stack=False):
    output = directory / "module.ll"
    reference = invoke("compile", source, output=output, stack=stack)
    ir = output.read_bytes()
    for _ in range(6 if source.parent.name == "cqrs-strict" else 2):
        output.unlink()
        assert invoke("compile", source, output=output, stack=stack, timed=True) == reference
        assert output.read_bytes() == ir, source
    output.unlink()


with TemporaryDirectory() as tmp:
    directory = Path(tmp)
    files = sorted(set(Path("examples").rglob("main.nx")) - {
        Path("examples/di-scopes/invalid/main.nx")
    })
    for source in files:
        compare(source, directory)
    source = Path("examples/enums/main.nx")
    compare(source, directory, stack=True)
    assert invoke("check", source) == invoke("check", source, timed=True)

    # A missing variant must fail at the same source position with either CLI.
    (directory / "mode.nx").write_text("enum Mode { First; Last; }")
    source = directory / "main.nx"
    source.write_text("""import { Mode } from './mode.nx';
class App {
  run() {
    match (Mode.First) { .First => {} }
    return 0.0;
  }
}""")
    error = invoke("check", source, success=False)
    assert "main.nx:4:5" in str(error) and ".Last" in str(error), error
    assert invoke("check", source, timed=True, success=False) == error
    output = directory / "invalid.ll"
    for timed in (False, True):
        assert invoke("compile", source, timed=timed, output=output, success=False) == error
        assert not output.exists()
    print(f"{len(files)} reproducible examples, CLI timings and diagnostics passed")
