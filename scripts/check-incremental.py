"""Compare independent CLI invocations, including warnings, positions and failures."""
from pathlib import Path
from shutil import copytree
from subprocess import run
from tempfile import TemporaryDirectory
from hashlib import sha256
import os
import sys

compiler = Path(sys.argv[1] if len(sys.argv) > 1 else "target/debug/naxus").resolve()


def compare(source, expected, stack=False, success=True):
    source = root / "examples" / source / "main.nx"
    output = root / "module.ll"

    def compile_once(incremental):
        output.unlink(missing_ok=True)
        args = [compiler, "compile", source, "-o", output]
        if stack:
            args.append("--di-stack")
        if incremental:
            args.extend(["--incremental", "--timings"])
        proc = run(args, cwd=root, text=True, capture_output=True)
        assert (proc.returncode == 0) == success, (source, proc.stderr)
        assert output.exists() == success, source
        messages = [line for line in proc.stderr.splitlines()
                    if not line.startswith(("timing ", "cache "))]
        if incremental:
            assert expected in proc.stderr, (source, expected, proc.stderr)
            if expected == "cache hit":
                assert "timing load " not in proc.stderr
        return proc.returncode, messages, proc.stdout, output.read_bytes() if success else None

    reference = compile_once(False)
    assert compile_once(True) == reference, source
    return reference[-1]


def edit(path, before, after):
    path = root / path
    text = path.read_text()
    assert before in text, path
    path.write_text(text.replace(before, after))


with TemporaryDirectory() as tmp:
    root = Path(tmp)
    for folder in ("examples", "packages",):
        copytree(folder, root / folder)
    examples = sorted(p.parent.relative_to(root / "examples")
                      for p in (root / "examples").rglob("main.nx")
                      if "di-scopes/invalid" not in str(p))
    for example in examples:
        compare(example, "cache miss")
        compare(example, "cache hit")
    before = compare("layout", "cache hit")
    edit("examples/layout/vector.nx", "@Align(16)", "@Align(8)")
    after = compare("layout", "parsed=1 ")
    assert before != after and b"@naxus_console_log_int(i64 32)" in after
    compare("layout", "cache hit")
    compare("enums", "cache miss", stack=True)
    compare("enums", "cache hit", stack=True)
    compare("enums", "cache hit")
    enum = "examples/enums/article-filter.nx"
    edit(enum, "All;", "All; Other;")
    compare("enums", "parsed=1 ", success=False)
    edit(enum, "All; Other;", "All;")
    compare("enums", "cache hit")
    edit("examples/generic-methods/main.nx", "return items[0]", "return fallback")
    compare("generic-methods", "parsed=1 ")
    service = "examples/io/fallback/file-service.nx"
    edit(service, ", private fallback: FileFallback", "")
    compare("io/fallback", "parsed=1 ", success=False)
    edit(service, "private files: Files", "private files: Files, private fallback: FileFallback")
    edit("examples/io/fallback/file-fallback.nx", "default.txt", "another.txt")
    compare("io/fallback", "parsed=1 ")
    edit("packages/@naxus/di/use-interceptor.nx", '"interceptor"', '"entry"')
    compare("io/fallback", "parsed=1 ", success=False)
    edit("packages/@naxus/di/use-interceptor.nx", '"entry"', '"interceptor"')
    # A nearer official package directory shadows the original even without a source edit.
    shadow = root / "examples/io/fallback/packages/@naxus"
    shadow.mkdir(parents=True)
    compare("io/fallback", "timing load ", success=False)
    shadow.rmdir()
    compare("io/fallback", "cache hit")

    # A changed alias must invalidate even when all old inputs still exist.
    demo = root / "examples/alias"
    demo.mkdir()
    (demo / "main.nx").write_text("import { Greeting } from '@app/greeting'; class App { constructor(private g: Greeting) {} run(){return this.g.text();} }")
    for folder in ("one", "two"):
        (demo / folder).mkdir()
        (demo / folder / "greeting.nx").write_text('class Greeting { text(){return "'+folder+'";} }')
    settings = demo / "naxus.toml"
    settings.write_text("name='demo'\nversion='1'\n[paths]\n'@app'='one'")
    first = compare("alias", "cache miss")
    compare("alias", "cache hit")
    settings.write_text(settings.read_text().replace("one", "two"))
    assert compare("alias", "timing load ") != first
    compare("alias", "cache hit")
    settings.write_text(settings.read_text().replace("two", "missing"))
    compare("alias", "timing load ", success=False)
    test = root / "examples/cqrs/queries/extra.test.nx"
    test.write_text("malformed test excluded from application imports")
    compare("cqrs", "cache hit")
    test.unlink()
    extra = root / "examples/cqrs/queries/extra.nx"
    extra.write_text("class Extra {}")
    compare("cqrs", "parsed=1 ")
    extra.rename(extra.with_name("wrong.nx"))
    compare("cqrs", "timing load ", success=False)
    extra.with_name("wrong.nx").unlink()
    compare("cqrs", "parsed=0 ")
    edit("packages/@naxus/cqrs/queries.nx", "@decorator()", "@decorator()\n")
    compare("cqrs", "parsed=1 ")
    old = compare("compiler-mini", "cache hit")
    main = root / "examples/compiler-mini/main.nx"
    stamp = main.stat()
    other = root / "other.ll"
    p = run([compiler, "compile", main, "--incremental", "-o", other], cwd=root,
            text=True, capture_output=True)
    assert p.returncode == 0 and other.read_bytes() == old and "cache " not in p.stderr
    edit("examples/compiler-mini/main.nx", "let x =", "let y =")
    os.utime(main, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert compare("compiler-mini", "parsed=1 ") != old
    edit("examples/compiler-mini/main.nx", "class App", "class {")
    compare("compiler-mini", "timing load ", success=False)
    edit("examples/compiler-mini/main.nx", "class {", "class App")
    compare("compiler-mini", "cache hit")

    cache = root / ".naxus/cache/v2"
    key = sha256(os.fsencode(main.resolve())).hexdigest()
    directory = cache / f"{key}-arena"
    manifest = directory / "manifest"
    ir = directory / "module.ll"

    # A hit needs no AST. An edit must not consume the old IR.
    packs = list(directory.glob("*.ast"))
    assert len(packs) == 2, packs
    for path in packs:
        path.rename(path.with_suffix(".hidden"))
    compare("compiler-mini", "cache hit")
    for path in packs:
        path.with_suffix(".hidden").rename(path)
    base = max(packs, key=lambda p: p.stat().st_size)
    stamp = base.stat()
    ir.unlink()
    edit("examples/compiler-mini/main.nx", "let y =", "let z =")
    compare("compiler-mini", "reused=9 parsed=1 ")
    assert base.stat().st_ino == stamp.st_ino and base.stat().st_mtime_ns == stamp.st_mtime_ns
    assert len(list(directory.glob("*.ast"))) == 2
    base.write_bytes(b"broken")
    compare("compiler-mini", "cache hit")
    edit("examples/compiler-mini/main.nx", "let z =", "let w =")
    compare("compiler-mini", "reused=0")
    compare("compiler-mini", "cache hit")
    for path in (manifest, ir):
        data = path.read_bytes()
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        compare("compiler-mini", "reused=0")
        compare("compiler-mini", "cache hit")
    manifest.write_bytes(b"broken")
    compare("compiler-mini", "reused=0")
    cache.rename(root / "old")
    cache.touch()
    compare("compiler-mini", "cache unavailable")
    print(f"{len(examples)} examples and incremental invalidation checks passed")
