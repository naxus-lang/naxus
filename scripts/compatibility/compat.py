"""Differential compiler survey. Execute only explicitly reviewed programs."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from scripts.bootstrap.instrument import instrument
from scripts.bootstrap.fixtures_support import copy_diagnostic, copy_graph

ROOT = Path(__file__).resolve().parents[2]
PROFILES = ("rust", "debug", "release")
PROBES = {
    "diagnostics/unknown": "return missing;",
    "diagnostics/unicode": 'let s = "語"; return missing;',
    "diagnostics/order": "let n = missing; return other;",
    "types/annotation": "let n: int = true; return 0.0;",
    "types/duplicate": "let n = 1; let n = 2; return 0.0;",
    "types/condition": "if (1) { return 1.0; } return 0.0;",
    "types/no-return": "let n = 1;",
    "types/unreachable": "return 1.0; return 2.0;",
    "ownership/move": "let a = new List<int> {}; let b = a; return double(a.length());",
    "arrays/zero": "let a = new Array<int, 0> {}; return double(a.length());",
    "arrays/bounds": "let a = new Array<int, 3> {}; return double(a[3]);",
    "arrays/negative": "let a = new Array<int, 3> {}; return double(a[-1]);",
    "arrays/constant": "let a = new Array<int, 3> {}; a[1 - 2] = 5; return 0.0;",
    "arrays/length": "let a = new Array<int, 3> {}; a[a.length()] = 5; return 0.0;",
    "arrays/valid": "let a = new Array<int, 3> {}; a[a.length() - 1] = 5; return double(a[2]);",
    "arrays/dynamic": "let a = new Array<int, 3> {}; let i = 3; return double(a[i]);",
    "numeric/overflow": "return double(9223372036854775808);",
    "numeric/divide": "return double(12 / 3);",
    "numeric/double": "return 2.0 * 3.0;",
    "numeric/nan": "if (0.0 / 0.0) { return 1.0; } return 2.0;",
    "numeric/predicates": "return (2.0 >= 2.0) + (1.0 != 3.0) + (2.0 == 2.0) + (4.0 > 2.0) + (3.0 <= 4.0);",
    "numeric/compare": "if (1.0 < 2.0) { return 7.0; } return 0.0;",
    "strings/unicode": 'console.log("日本語"); return double("日本語".length());',
}
RUN = {"examples/strings/main.nx", "fixtures/records", "fixtures/paths", "examples/io/main.nx",
       "arrays/valid", "types/condition", "numeric/nan", "numeric/predicates",
       "arrays/dynamic", "numeric/divide", "numeric/double", "numeric/compare", "strings/unicode"}


def cases(tmp):
    for entry in sorted((ROOT / "examples").rglob("main.nx")):
        yield str(entry.relative_to(ROOT)), entry
    yield "compiler/self", ROOT / "naxus-compiler/src/main.nx"
    for entry in sorted(ROOT.glob("scripts/bootstrap/fixtures/*/main.nx")):
        name = entry.parent.name
        folder = tmp / "fixtures" / name
        shutil.copytree(entry.parent, folder)
        if name in ("records", "graph"):
            for file in ("declaration.nx", "import-edge.nx"):
                shutil.copy(ROOT / "naxus-compiler/src/source" / file, folder)
        if name == "graph":
            copy_graph(ROOT / "naxus-compiler/src", folder)
        if name in ("returned", "interceptor", "iostatus"):
            for file in ("syntax-error.nx", "errors.nx"):
                copy_diagnostic(ROOT / "naxus-compiler/src", file, folder)
        yield "fixtures/" + name, folder / "main.nx"
    for name, body in PROBES.items():
        yield name, write(tmp, name, "class App { run() { " + body + " } }")
    # Only literal, self-contained main files, never evaluate Rust expressions.
    pattern = r'\.write\(\s*"main\.nx",\s*r#"(.*?)"#\s*,?\s*\)'
    for spec in sorted((ROOT / "rust-compiler/crates/naxus-syntax/tests").glob("*.spec.rs")):
        for i, match in enumerate(re.finditer(pattern, spec.read_text(), re.S)):
            source = match[1]
            if '"#' in source or 'import ' in source or 'class App ' not in source:
                continue
            name = f"spec/{spec.name.split('.')[0]}/{i}"
            yield name, write(tmp, name, source)


def write(tmp, name, source):
    entry = tmp / name / "main.nx"
    entry.parent.mkdir(parents=True)
    entry.write_text(source)
    return entry


def run(args, cwd=ROOT):
    return subprocess.run(args, cwd=cwd, capture_output=True, timeout=60)


def diagnostics(data, entry):
    text = data.decode(errors="replace").replace(str(entry.parent), "$DIR")
    # Keep order, including unstructured continuation lines.
    text = re.sub(r'(?m)^([^\n]+):(\d+):(\d+) !> ', r'\1\n\2\n\3\n', text)
    return text.splitlines()


def execute(ir, name, profile):
    work = ir.parent / "work"
    work.mkdir()
    runtime = ["runtime/naxus_rt.c", "runtime/naxus_list.c"]
    flags = ["-O2" if profile == "release" else "-O0"]
    if name == "examples/io/main.nx":
        (work / "packet.bin").write_bytes(bytes(range(256)) * 17)
        runtime.append("scripts/io/track-io.c")
        if sys.platform == "darwin":
            flags.append("-liconv")
    if profile == "debug":
        instrument(ir)
        flags.extend(["-fsanitize=address", "-include", "scripts/track-alloc.h", "scripts/track-alloc.c"])
    clang = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
    exe = ir.with_suffix("")
    link = run([*clang, "-Wno-override-module", *flags, ir, *runtime, "-o", exe])
    if link.returncode:
        return {"error": "link", "detail": link.stderr.decode(errors="replace")}
    p = run([exe], work)
    err = p.stderr
    if profile == "debug":
        if b"live=0\n" not in err or b"AddressSanitizer" in err:
            return {"error": "memory", "detail": err.decode(errors="replace")}
        err = err.replace(b"live=0\n", b"", 1)
    files = {str(f.relative_to(work)): f.read_bytes().hex() if f.is_file() else None
             for f in work.rglob("*")}
    if p.returncode < 0:
        return {"error": "signal", "detail": p.returncode}
    return {"exit": p.returncode, "stdout": p.stdout.hex(), "stderr": err.hex(), "files": files}


def compiler(profile):
    return ROOT / ("target/debug/naxus" if profile == "rust" else f"naxus-compiler/out/{profile}/naxus")


def measure(entry, profile, folder):
    folder.mkdir()
    ir = folder / "program.ll"
    rust = profile == "rust"
    binary = compiler(profile)
    p = run([binary, "compile", entry, "-o" if rust else ROOT / "packages", ir])
    diag = diagnostics(p.stdout + p.stderr, entry)
    if p.returncode not in (0, 1) or ir.exists() != (p.returncode == 0):
        return {"error": "compiler", "exit": p.returncode, "detail": diag}
    if p.returncode:
        if not diag or any("panicked at" in line for line in diag):
            return {"error": "compiler", "exit": p.returncode, "detail": diag}
        return {"accepted": False, "diagnostics": diag}
    check = run(["llvm-as", ir, "-o", "/dev/null"])
    if check.returncode:
        return {"error": "invalid-ir", "detail": check.stderr.decode(errors="replace")}
    return {"accepted": True}


def compare(ref, actual):
    if "error" in ref:
        return "reference-error"
    if "error" in actual:
        return actual["error"]
    if ref["accepted"] != actual["accepted"]:
        return "over-reject" if ref["accepted"] else "false-accept"
    if not ref["accepted"]:
        return "reject-match" if ref == actual else "diagnostic-diff"
    if "runtime" not in ref:
        return "compile-match"
    return "run-match" if ref == actual else "runtime-diff"


def survey(name, entry, folder):
    results = {}
    for profile in PROFILES:
        dest = folder / profile
        try:
            result = measure(entry, profile, dest)
            if name in RUN and result.get("accepted") and (
                    profile == "rust" or results["rust"].get("accepted")):
                runtime = execute(dest / "program.ll", name, profile)
                if "error" in runtime:
                    result.update(runtime)
                else:
                    result["runtime"] = runtime
        except subprocess.TimeoutExpired:
            result = {"error": "timeout"}
        results[profile] = result
    return {"results": results, "status": {p: compare(results["rust"], results[p]) for p in PROFILES[1:]}}


def regression(name, status):
    if name in RUN:
        return status != "run-match"
    if name.startswith("diagnostics/") or name == "examples/di-scopes/invalid/main.nx":
        return status != "reject-match"
    if name in ("arrays/negative", "arrays/constant", "arrays/length", "arrays/bounds"):
        return status not in ("reject-match", "diagnostic-diff")
    if name.startswith("fixtures/") or name in ("compiler/self", "examples/main.nx", "numeric/overflow"):
        return status != "compile-match"
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--filter", default="")
    parser.add_argument("--strict", action="store_true", help="fail on all differences")
    args = parser.parse_args()
    if args.report.exists():
        parser.error("use a fresh report path")
    rows = {}
    with TemporaryDirectory() as d:
        for name, entry in cases(Path(d).resolve()):
            if args.filter not in name:
                continue
            with TemporaryDirectory() as out:
                rows[name] = survey(name, entry, Path(out).resolve())
    if not rows:
        parser.error("no matching cases")
    counts = {p: Counter(row["status"][p] for row in rows.values()) for p in PROFILES[1:]}
    groups = {}
    regressions = []
    for name, row in rows.items():
        parts = name.split("/")
        feature = parts[1] if parts[0] in ("examples", "spec", "fixtures") else parts[0]
        group = groups.setdefault(feature, {p: Counter() for p in PROFILES[1:]})
        for profile, status in row["status"].items():
            group[profile][status] += 1
            if regression(name, status):
                regressions.append([name, profile, status])
    report = {"revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
              "dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)),
              "binaries": {p: sha256(compiler(p).read_bytes()).hexdigest() for p in PROFILES},
              "counts": counts, "features": groups, "regressions": regressions, "cases": rows}
    with args.report.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(len(rows), counts)
    allowed = {"run-match", "compile-match", "reject-match"}
    if not args.strict:
        allowed.update(("diagnostic-diff", "over-reject"))
    if regressions:
        print("Regressions:", regressions)
    return int(bool(regressions) or any(set(c) - allowed for c in counts.values()))


if __name__ == "__main__":
    sys.exit(main())
