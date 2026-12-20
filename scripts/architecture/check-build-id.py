"""An LLVM-only source edit must invalidate a previous CLI incremental cache."""
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def check(work):
    # Edit an isolated copy. Use a separate target so a developer's binary
    # and incremental cache cannot be replaced by this test.
    for path in ("Cargo.toml", "Cargo.lock", "backend/llvm/VERSION",
                 "backend/llvm/src/llvm.c", "backend/llvm/include/naxus_llvm.h", "examples/main.nx", "packages/@naxus/test/test-ffi.nx",
                 "packages/@naxus/http/http-router.nx"):
        target = work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target)
    for directory in ("rust-compiler",):
        shutil.copytree(ROOT / directory, work / directory)
    compiler = work / "target/debug/naxus"
    source = work / "main.nx"
    source.write_text("class App { run() { return 42.0; } }\n")

    def build():
        subprocess.run(["cargo", "build", "--locked", "--offline", "--target-dir",
                        work / "target"], cwd=work, check=True)

    def emit(hit=None):
        flags = [] if hit is None else ["--incremental", "--timings"]
        output = work / "main.ll"
        output.unlink(missing_ok=True)
        result = subprocess.run([compiler, "compile", source, "-o", output, *flags],
                                cwd=work, capture_output=True, text=True, check=True)
        if hit is not None and ("cache hit" in result.stderr.splitlines()) != hit:
            raise AssertionError(result.stderr)
        return output.read_bytes()

    build()
    before = emit(False)
    if not before or emit(True) != before:
        raise AssertionError("initial cache hit returned different IR")
    guide = work / "rust-compiler/crates/naxus-codegen-llvm/src/README.md"
    with guide.open("a") as file:
        file.write("\nGuide-only edit\n")
    build()
    if emit(True) != before:
        raise AssertionError("guide change invalidated the cached IR")
    with (work / "rust-compiler/crates/naxus-codegen-llvm/src/module/symbols.rs").open("a") as file:
        file.write("\n// Invalidate the build ID without changing program semantics.\n")
    build()
    after = emit(False)
    if after != before or emit(True) != after or emit() != after:
        raise AssertionError("rebuilt LLVM IR did not match normal emission")


with tempfile.TemporaryDirectory() as tmp:
    check(Path(tmp).resolve())
print("Guide edit preserved the cache. LLVM-only edit invalidated the old IR and matched an uncached build")
