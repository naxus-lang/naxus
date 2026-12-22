"""Run the public SDK's test lifecycle, mocks and coverage fixture on both CLIs."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

FIXTURES = Path(__file__).with_name("suites")


def exercise(executable, root):
    root.mkdir()
    env = {**os.environ, "HOME": str(root), "TMPDIR": str(root)}
    env.pop("NAXUS_SDK", None)
    subprocess.run([executable, "new", "demo"], cwd=root, env=env, capture_output=True,
                   timeout=20, check=True)
    project = root / "demo"
    for file in FIXTURES.glob("*.nx"):
        shutil.copyfile(file, project / "src" / file.name)
    result = subprocess.run([executable, "test", "--coverage", "--all", "--jobs", "2", "--json"],
                            cwd=project, env=env, capture_output=True, text=True, timeout=120)
    try:
        cases = [(row["name"], row["status"]) for row in json.loads(result.stdout)]
    except (TypeError, ValueError, KeyError):
        return {"code": result.returncode, "error": (result.stdout + result.stderr)[:512]}
    coverage = {label: cells for label, *cells in (
        [cell.strip() for cell in line.split("│")] for line in result.stderr.splitlines() if "│" in line)}
    return {"code": result.returncode, "cases": cases, "coverage": coverage}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="naxus-suite-") as folder:
        work = Path(folder).resolve()
        reference = exercise(args.baseline.resolve(), work / "baseline")
        if (reference["code"] or [v for _, v in reference.get("cases", [])] !=
                ["passed"] * 3 + ["skipped", "passed"] or
                reference["coverage"].get("Covered") != ["2/5", "2/4", "3/6", "1/2", ""]):
            raise RuntimeError(f"unexpected reference result: {reference}")
        current = exercise(args.candidate.resolve(), work / "candidate")
        print(json.dumps({"baseline": reference, "candidate": current}, ensure_ascii=False, indent=2))
        return int(current != reference)


if __name__ == "__main__":
    raise SystemExit(main())
