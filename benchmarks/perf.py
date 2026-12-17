"""Run from any directory inside the compiler toolchain environment."""
import argparse
import copy
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import sys
from tempfile import TemporaryDirectory

from adapter import HERE, build, digest, fingerprint, inputs, run, script
from measure import measure
from report import compare, markdown


def environment(cc):
    cpu = platform.machine()
    if sys.platform == "darwin":
        cpu = run(["sysctl", "-n", "machdep.cpu.brand_string"]).stdout.strip()
    elif Path("/proc/cpuinfo").exists():
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    env = {"system": platform.platform(), "cpu": cpu, "python": platform.python_version()}
    for key, tool in (("clang", cc), ("llvm", "llvm-as"), ("rust", "rustc"), ("cargo", "cargo")):
        lines = run([tool, "--version"]).stdout.strip().splitlines()
        env[key] = next((line.strip() for line in lines if "LLVM version" in line), lines[0])
    return env


def validate(old, current):
    for key in ("schema", "environment", "inputs", "harness", "runs", "sizes", "quick"):
        if old.get(key) != current[key]:
            raise ValueError(f"incompatible report: {key}")


def execute(args, out):
    repo = args.compiler.resolve()
    sizes = args.sizes if args.sizes is not None else ([] if args.quick else [100, 1000, 5000])
    runs = args.runs or (3 if args.quick else 11)
    cc = script(repo, "split_build").clang_path()
    label = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    mode = "history" if args.against else "paired" if args.compare else "single"
    if args.calibrate:
        mode = "calibration"
    harness = [HERE / f for f in ("driver.c", "rss.c", "measure.py", "adapter.py", "perf.py")]
    if args.async_only:
        harness.append(HERE / "async_cases.py")
    harness += [repo / "scripts" / f for f in ("track-alloc.c", "track-alloc.h", "di_tree.py")]
    data = {"schema": 1, "id": label, "mode": mode, "paired": bool(args.compare or args.calibrate),
            "quick": args.quick, "sizes": sizes, "steps": args.steps, "shared": args.shared, "runs": runs,
            "environment": environment(cc), "harness": {p.name: digest(p) for p in harness},
            "rules": json.loads(args.rules.read_text())}
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp:
        temp = Path(tmp).resolve()
        if args.async_only:
            from async_cases import inputs as async_inputs
            cases = async_inputs(temp)
        else:
            cases = inputs(repo, temp, args.quick, sizes, args.steps, args.shared, args.scale_only)
        data["inputs"] = fingerprint(temp, cases)
        builds = {}
        if args.against:
            old = json.loads(args.against.read_text())
            validate(old, data)
            data["baseline"] = old["target"]
            data["baseline_id"] = old["id"]
        if args.compare:
            builds["baseline"] = build(repo, temp, out, args.compare)
        target = build(repo, temp, out)
        if args.calibrate:
            builds["baseline"] = copy.deepcopy(target)
        builds["target"] = target
        measure(repo, temp, cases, builds, runs, cc, args.steps)
        for key, value in builds.items():
            data[key] = value[2]
    data["summary"] = compare(data)
    print(dict(Counter(row[-1] for row in data["summary"])))
    for name, key, a, b, status in data["summary"]:
        if status in ("REVIEW", "WARN"):
            print(f"{status} {name} {key}: {a:.3f} -> {b:.3f}")
    folder = out / "results" / label
    folder.mkdir(parents=True)
    (folder / "report.md").write_text(markdown(data))
    (folder / "report.json").write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    print(folder / "report.md")
    return 2 if args.strict and any(r[-1] == "REVIEW" for r in data["summary"]) else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", type=Path, default=HERE.parent)
    p.add_argument("--out", type=Path)
    p.add_argument("--async-only", action="store_true", help="measure bounded Future and Task cases")
    p.add_argument("--quick", action="store_true")
    p.add_argument("--runs", type=int)
    p.add_argument("--sizes", nargs="+", type=int)
    p.add_argument("--steps", type=int, default=8, help="additions per generated method")
    p.add_argument("--shared", action="store_true", help="edit a provider used by all leaves")
    p.add_argument("--scale-only", action="store_true", help="measure only generated DI inputs")
    p.add_argument("--strict", action="store_true", help="exit 2 on REVIEW")
    p.add_argument("--rules", type=Path, default=HERE / "thresholds.json")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--compare", metavar="COMMIT")
    group.add_argument("--calibrate", action="store_true", help="pair the working binary with itself")
    group.add_argument("--against", type=Path, metavar="REPORT_JSON")
    group.add_argument("--history", action="store_true")
    args = p.parse_args()
    if args.runs is not None and args.runs < 1:
        p.error("runs must be positive")
    if args.steps < 1 or (args.scale_only and args.quick and not args.sizes):
        p.error("positive steps and at least one size required")
    if args.sizes and (min(args.sizes) < (3 if args.shared else 2) or len(set(args.sizes)) != len(args.sizes)):
        p.error("distinct sizes >= 2 (shared: 3) required")
    if args.strict and not (args.compare or args.against):
        p.error("--strict requires --compare or --against")
    out = (args.out or args.compiler / "out/perf").resolve()
    if args.history:
        for path in sorted((out / "results").glob("*/report.json")):
            data = json.loads(path.read_text())
            print(data["id"], data["target"]["commit"][:10], data["mode"],
                  dict(Counter(row[-1] for row in data["summary"])))
        for path in sorted((out / "languages").glob("*/report.json")):
            data = json.loads(path.read_text())
            print(data["id"], data.get("suite", "languages"), ",".join(data["versions"]), ",".join(data["cases"]))
        for path in sorted((out / "async-languages").glob("*/report.json")):
            data = json.loads(path.read_text())
            cases = [f"{c['case']}/{c['width']}" for c in data["cases"]]
            print(data["id"], "async-languages", ",".join(data["versions"]), ",".join(cases))
        for path in sorted((out / "stress").glob("*/report.json")):
            data = json.loads(path.read_text())
            print(data["id"], "stress", data["compiler"]["commit"][:10], data["types"], data["nodes"])
        return 0
    return execute(args, out)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, OSError) as exc:
        sys.exit(str(exc))
