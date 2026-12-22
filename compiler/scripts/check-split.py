"""Compare linked programs. Never run DB or server examples."""
import argparse
import sys
from pathlib import Path
from shutil import copytree
from subprocess import run
from tempfile import TemporaryDirectory

from split_build import Builder, ROOT, command


parser = argparse.ArgumentParser()
parser.add_argument("--thinlto", action="store_true", help="also test direct splitting with ThinLTO at -O2")
args = parser.parse_args()


def execute(path):
    p = run([path], cwd=root, capture_output=True, timeout=15)
    assert p.returncode >= 0, p
    return p.returncode, p.stdout, p.stderr


def compare(example, opt, stack=False, expected_hits=None):
    source = root / "examples" / example / "main.nx"
    exe = root / "app"
    builder.build(source, exe, links, 1, opt, stack)
    reference = execute(exe)
    modes = [(False, False), (True, False)]
    if args.thinlto and opt == "-O2":
        modes.append((True, True))
    for direct, thin in modes:
        stats = builder.build(source, exe, links, 4, opt, stack, direct=direct, thinlto=thin)
        actual = execute(exe)
        assert actual == reference, (example, opt, stack, direct, thin, actual, reference)
        if expected_hits is not None:
            assert stats["reused"] == expected_hits, (example, direct, thin, stats)
    return actual


with TemporaryDirectory() as tmp:
    root = Path(tmp)
    for folder in ("examples", "packages",):
        copytree(ROOT / folder, root / folder)
    builder = Builder(ROOT / "target/release/naxus", root / "objects")
    links = []
    for name in ("rt", "list", "map", "json", "io"):
        obj = root / f"{name}.o"
        command(builder.clang, "-c", ROOT / "runtime" / f"naxus_{name}.c", "-o", obj)
        links.append(obj)
    if sys.platform == "darwin":
        links.append("-liconv")
    (root / "default.txt").write_text("fallback")
    # Check all generated modules, including examples that depend on external services.
    count = 0
    for source in sorted((root / "examples").rglob("main.nx")):
        if source.parent.name == "invalid":
            continue
        ir = root / "module.ll"
        command(builder.compiler, "compile", source, "-o", ir)
        command(builder.splitter, "-j", "4", "-o", root / "chunk", ir)
        for i in range(4):
            command("opt", "-passes=verify", "-disable-output", root / f"chunk{i}")
        destination = root / f"direct-{count}"
        command(builder.compiler, "compile", source, "--emit-units", "4", "-o", destination)
        parts = [destination / f"unit{i}.ll" for i in range(4)]
        for part in parts:
            command("opt", "-passes=verify", "-disable-output", part)
        command("llvm-link", *parts, "-o", root / "joined.bc")
        count += 1
    # The directly generated unit boundaries and contents must be stable.
    bench = root / "examples/bench/main.nx"
    for n in (2, 3, 8):
        for repeat in range(2):
            dest = root / f"direct-{n}-{repeat}"
            command(builder.compiler, "compile", bench, "--emit-units", str(n), "-o", dest)
            contents = [p.read_bytes() for p in sorted(dest.glob("unit*.ll"))]
            assert len(contents) == n
            if repeat:
                assert contents == previous
            previous = contents
        assert sum(b"define double @BenchService_run(" in part for part in contents) == 1
        assert any(b"define double @BenchService_run(" in part
                   and b"define void @BenchService_init(" in part for part in contents)
    for flags in (["--emit-units", "4"], ["--emit-units", "1", "-o", root / "invalid"],
                  ["--emit-units", "65", "-o", root / "invalid"],
                  ["--emit-units", "4", "--incremental", "-o", root / "invalid"]):
        result = run([builder.compiler, "compile", bench, *flags], capture_output=True)
        assert result.returncode == 1 and b"--emit-units" in result.stderr
        assert not (root / "invalid").exists()
    # Exercise the public driver separately from the benchmark API.
    cli = [sys.executable, ROOT / "scripts/split_build.py", bench,
           "--cache", root / "cli-cache", "-o", root / "cli-app"]
    for flags, hits in (([], "0/4"), (["--direct"], "4/4"), (["--external"], "0/4"),
                        ([], "4/4"), (["--units", "1"], "0/1")):
        result = run([*cli, *flags], cwd=root, check=True, capture_output=True, text=True)
        assert f"objects reused={hits}" in result.stdout, result
        assert execute(root / "cli-app")[0] == 8
    for flags in (["--external", "--direct"], ["--external", "--thinlto"],
                  ["--units", "1", "--thinlto"], ["--incremental"], ["--units", "65"]):
        result = run([*cli, *flags], cwd=root, capture_output=True)
        assert result.returncode == 2 and b"error:" in result.stderr, result
    for opt in ("-O0", "-O2"):
        for case in ("layout", "compiler-mini", "generic-methods", "enums", "cqrs", "io/fallback"):
            result = compare(case, opt, expected_hits=0)
            assert result[0] == 0, (case, result)
            if case == "io/fallback":
                assert result[1] == b"fallback\ncontinued\n", result
        for extra in ("object", "json-list", "compose"):
            compare(extra, opt, expected_hits=0)
        compare("enums", opt, stack=True, expected_hits=0)
        assert compare("bench", opt, expected_hits=0)[0] == 8
        assert compare("bench", opt, expected_hits=4)[0] == 8
        service = root / "examples/bench/bench-service.nx"
        text = service.read_text()
        service.write_text(text.replace("10001.0", "10002.0"))
        assert compare("bench", opt, expected_hits=3)[0] == (8 + 10001) % 256
        service.write_text(text)
    # Damage one object in every slot group. The next link must repair that unit.
    for obj in (root / "objects").rglob("0.o"):
        obj.write_bytes(b"truncated")
    compare("compiler-mini", "-O2", expected_hits=3)
    app = root / "examples/compiler-mini/main.nx"
    app.write_text(app.read_text().replace("let x = 1 + 2;", "let x = 1 + ;"))
    code, stdout, _ = compare("compiler-mini", "-O2")
    assert (code, stdout) == (1, b"syntax error at\n12\n")
    if args.thinlto:
        assert any((root / "objects").glob("*/thin/*/native/llvmcache-*")), "empty ThinLTO cache"
        print("ThinLTO native cache populated, linked results and bitcode recovery passed")
    print(f"{count} examples verified with external and direct splitting, AOT and reuse passed")
