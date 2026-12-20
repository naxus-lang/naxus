"""Keep SDK-only split AOT and the Rust CLI in sync at the loader boundaries."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from split_build import MAX_PARSE_JOBS, validate_jobs


def main():
    cli = ROOT / "target/debug/naxus"
    help_text = subprocess.run([cli, "--help"], text=True, capture_output=True)
    assert MAX_PARSE_JOBS == 64
    assert f"--parse-jobs 1..{MAX_PARSE_JOBS}" in help_text.stdout + help_text.stderr
    with TemporaryDirectory() as tmp:
        reference = {}
        for jobs in (0, 1, 64, 65):
            valid = jobs in (1, 64)
            try:
                validate_jobs(1, jobs)
            except ValueError as error:
                assert not valid and "parse-jobs" in str(error)
            else:
                assert valid
            for units in (1, 2):
                dest = Path(tmp) / f"{jobs}-{units}"
                args = [cli, "compile", "examples/numeric/main.nx", "--parse-jobs", str(jobs), "-o", dest]
                if units > 1:
                    args.extend(["--emit-units", str(units)])
                result = subprocess.run(args, cwd=ROOT, text=True, capture_output=True)
                assert result.returncode == (0 if valid else 1), (args, result.stderr)
                if not valid:
                    assert "--parse-jobs" in result.stderr and not dest.exists()
                    continue
                files = sorted(dest.glob("*.ll")) if units > 1 else [dest]
                ir = [p.read_bytes() for p in files]
                assert len(ir) == units and ir == reference.setdefault(units, ir)
    print("parse-jobs: help, combined, split and SDK limits match at 0, 1, 64, 65")


if __name__ == "__main__":
    main()
