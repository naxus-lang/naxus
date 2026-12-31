"""Compare the Naxus parser with naxus-syntax from the compiler repository root."""
import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from bootstrap.instrument import instrument
from bootstrap.tooling_boundaries import check_link_inputs, compiler_sources

from self_hosting.cases import extensions, legacy, wrap
from self_hosting.compare import (
    PROJECT, actual, alpha_sources, build, check_declarations, check_imports,
    check_tokens, compare, reference, sources,
)
from self_hosting.tree import normalize
from self_hosting.fixture import workspace_sdk


def instrumented(base, project, runtime):
    ir, exe = base / "self.ll", base / "self-asan"
    subprocess.run([workspace_sdk() / "bin/naxus-compiler", "compile",
                    project / "src/main.nx", "packages", ir], check=True)
    subprocess.run(["llvm-as", ir, "-o", "/dev/null"], check=True)
    instrument(ir)
    clang = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
    args = [*clang, "-O2", "-Wno-override-module", "-fsanitize=address",
            "-include", "scripts/track-alloc.h", ir, "scripts/track-alloc.c", *runtime, "-o", exe]
    check_link_inputs(args)
    subprocess.run(args, check=True)
    return exe


def check_driver_memory(base):
    entry = Path("src/main.nx")
    exe = instrumented(base, Path("."), compiler_sources(Path(".")))
    for command, source, status in (("imports", entry, 0), ("check", Path("examples/main.nx"), 0),
                                    ("check", base / "invalid.nx", 1)):
        if status:
            source.write_text("class Invalid { run() { return unknown; } }")
        p = subprocess.run([exe, command, source, "packages"], capture_output=True, text=True, timeout=30)
        if p.returncode != status or p.stderr != "live=0\n":
            raise RuntimeError(f"driver {command}: exit={p.returncode} {p.stderr[:500]}")
    print("driver: imports, DI and failed check passed under ASan, live=0")


def case_reference(base, label, src, valid):
    (base / "input.nx").write_bytes(src.encode())
    ref = reference(base)
    # Rust reserves 'from' even for local names. Retain its actual lexer
    # output and check its precise rejection, then compare the entire AST
    # with an equal-width identifier in the reference input only.
    if valid and ref[-1].startswith("parse ") and "let from =" in src:
        start = src.index("let from =") + 4
        compare([f"parse {start}"], ref[-1:], label)
        assert "nxid" not in src
        renamed = list(src)
        for token in ref[:ref.index("AST")]:
            kind, left, right = token.split()
            if kind == "From" and int(left) >= start:
                renamed[int(left):int(right)] = "nxid"
        (base / "input.nx").write_text("".join(renamed))
        other = reference(base)
        (base / "input.nx").write_text(src)
        ref = ref[:-1] + [row.replace("nxid", "from") for row in other[other.index("AST")+1:]]
    failed = ref[-1].startswith(("lex ", "parse "))
    if failed == valid:
        raise AssertionError(f"{label}: unexpected Rust result {ref[-2:]} for {src[:200]}")
    return ref


def check_case(base, programs, label, src, valid, diagnostic=None):
    ref = case_reference(base, label, src, valid)
    if diagnostic is not None:
        compare([diagnostic], ref[-1:], label)
    # Rust erases the spelling of the i64 type. Check its original projection
    # AND each spelling using the same Naxus arena and equal-width token spans.
    # A wrong edge from an i64 annotation to an int token must still fail.
    shadow = None
    if valid and "i64" in src:
        renamed = list(src)
        for token in ref[:ref.index("AST")]:
            kind, left, right = token.split()
            if kind == "Identifier" and src[int(left):int(right)] == "i64":
                renamed[int(left):int(right)] = "z64"
        alternate = "".join(renamed)
        if alternate != src:
            shadow = case_reference(base, label, alternate, True)
            (base / "input.nx").write_bytes(src.encode())
    previous = None
    for profile, exe in programs.items():
        where = f"{label} {profile}"
        try:
            lines = actual(exe, base, valid, tracked=profile == "asan")
            out = normalize(src, lines, rust_types=True)
            compare(ref, out, where)
            if shadow is not None:
                compare(shadow, normalize(alternate, lines), where + " exact type spelling")
            if previous is not None:
                compare(previous, lines, where + " raw output")
            previous = lines
        except Exception as err:
            raise AssertionError(f"{where}: {src[:160]}: {err}") from err
    if src == wrap('offsetOf<Box<i64>>("value")'):
        compare(["str 76616c7565", "generic offsetOf<Box<int>> 1", "return", "endblock", "end"],
                ref[-5:], label)
    if src == wrap("1+2*3"):
        compare(["int 1", "int 2", "int 3", "bin *", "bin +", "return", "endblock", "end"],
                ref[-8:], label)


def check_group(base, programs, name, cases):
    counts = [0, 0]
    for i, (src, valid) in enumerate(cases):
        check_case(base, programs, f"{name} #{i}", src, valid)
        counts[valid] += 1
    print(f"{name}: valid={counts[1]} invalid={counts[0]} matched", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generated", type=int, default=0)
    part = parser.add_mutually_exclusive_group()
    part.add_argument("--tokens-only", action="store_true")
    part.add_argument("--driver-only", action="store_true")
    part.add_argument("--cases-only", action="store_true")
    parser.add_argument("--compiler", type=Path,
                        help="compiler for both project profiles, e.g. the Alpha SDK bin/naxus")
    parser.add_argument("--project-only", action="store_true",
                        help="check both profiles without the separately instrumented runtime")
    parser.add_argument("--alpha-inputs", action="store_true",
                        help="also read the fixed ten parser sources from Git v0.1.0-alpha.1")
    args = parser.parse_args()
    compiler = args.compiler.resolve() if args.compiler else workspace_sdk() / "bin/naxus"
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        if args.driver_only:
            if args.project_only:
                parser.error("the driver needs the separately instrumented runtime")
            check_driver_memory(base)
            return
        current = sources(base)
        baseline = alpha_sources() if args.alpha_inputs else {}
        files = current | {"alpha/" + name: src for name, src in baseline.items()}
        if not args.cases_only:
            check_tokens(compiler, base, files)
        if args.tokens_only:
            return
        programs = {p: build(compiler, base, p) for p in ("debug", "release")}
        if not args.project_only:
            if not args.cases_only:
                check_driver_memory(base)
            runtime = [f"runtime/naxus_{unit}.c" for unit in ("rt", "io", "map", "list", "json")]
            programs["asan"] = instrumented(base, PROJECT, runtime)
        for profile in ("debug", "release"):
            check_imports(base, programs[profile])
            check_declarations(base, programs[profile])
        for name, source in files.items():
            check_case(base, programs, name, source, True)
        check_case(base, programs, "integer type spellings",
                   "struct Widths { native: int; wide: i64; small: i32; }", True)
        print(f"{', '.join(programs)}: {len(files)} sources, import and declaration controls passed", flush=True)
        # Fixed offsets independent of both implementations, including Unicode.
        check_case(base, programs, "unterminated string", "'猫𠮷", False, "lex 3")
        prefix = "// 猫𠮷\r\nclass X { run() { return "
        check_case(base, programs, "missing value", prefix + "; } }", False, f"parse {len(prefix)}")
        check_group(base, programs, "extensions", extensions())
        check_group(base, programs, "seed=1500", legacy(args.generated, baseline))


if __name__ == "__main__":
    main()
