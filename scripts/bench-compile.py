"""Sample compiler timings independently of startup and the native toolchain."""
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory


def measure(command, source, output):
    args = ["target/release/naxus", command, source, "--timings"]
    if command == "compile":
        args.extend(["-o", output])
    result = run(args, text=True, capture_output=True)
    if result.returncode:
        raise SystemExit(result.stderr)
    return {fields[1]: int(fields[2]) for line in result.stderr.splitlines()
            if (fields := line.split()) and fields[0] == "timing"}


with TemporaryDirectory() as tmp:
    print("Median of 11 runs after one warmup, in microseconds")
    print("example command load resolve check emit write total")
    for example in ("compiler-mini", "interceptors", "cqrs-strict"):
        for command in ("check", "compile"):
            args = command, Path("examples") / example / "main.nx", Path(tmp) / "output.ll"
            measure(*args)
            samples = [measure(*args) for _ in range(11)]
            phases = ["load", "resolve", "check", "emit", "write", "total"]
            values = [median(s[p] for s in samples) if p in samples[0] else "-" for p in phases]
            print(example, command, *values)
