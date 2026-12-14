"""Compare full, empty, unchanged and one-file builds in separate processes."""
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory
from shutil import copytree

compiler = Path("target/release/naxus").resolve()
print("Median of 11 runs after one warmup (us, including cache I/O)")
print("example mode lookup load resolve check emit write cache_store total")
with TemporaryDirectory() as root:
    root = Path(root)
    for folder in ("examples", "stdlib", "packages"):
        copytree(folder, root / folder)
    for example in ("compiler-mini", "interceptors", "cqrs-strict"):
        source = root / "examples" / example / "main.nx"
        original = source.read_bytes()
        assert b"return 0.0;" in original
        for mode in ("full", "cold", "hit", "edit"):
            samples = []
            for i in range(12):
                # Separate working directories give cold runs an empty cache.
                cwd = root / (f"{example}-{i}" if mode == "cold" else "shared")
                cwd.mkdir(exist_ok=True)
                if mode == "edit":
                    # A revert may still have an AST in an earlier pack.
                    source.write_bytes(original.replace(b"return 0.0;", f"return {i+1}.0;".encode()))
                args = [compiler, "compile", source, "-o", "out.ll", "--timings"]
                if mode != "full":
                    args.append("--incremental")
                p = run(args, cwd=cwd, text=True, capture_output=True)
                assert p.returncode == 0, p.stderr
                if mode == "cold":
                    assert "reused=0 " in p.stderr and "cache unavailable" not in p.stderr
                if mode == "hit" and i:
                    assert "cache hit" in p.stderr, p.stderr
                if mode == "edit":
                    assert "parsed=1 " in p.stderr, p.stderr
                if i:
                    samples.append({f[1]: int(f[2]) for line in p.stderr.splitlines()
                                    if (f := line.split()) and f[0] == "timing"})
            phases = "lookup load resolve check emit write cache_store total".split()
            print(example, mode, *(median(s[p] for s in samples) if p in samples[0] else "-" for p in phases))
