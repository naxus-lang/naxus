"""Compare each edit with an independent invocation of the same SDK."""
import os
import method_recovery
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory


def edits(root, run):
    a, b = root / "a", root / "b"
    for folder, entry in [(a, "main.nx"), (b, "other/main.nx")]:
        (folder / "other").mkdir(parents=True)
        (folder / "naxus.toml").write_text(f'name = "sample"\nversion = "0.1.0"\nentry = "{entry}"\n')
        (folder / "other/main.nx").write_text("class App { run() { return missing; } }")
        (folder / "main.nx").write_text("import { Item } from './item.nx';\nclass App { constructor(private item: Item) {} run() { return this.item.text(); } }")
    main, dep = a / "main.nx", a / "item.nx"
    saved = 'class Item { text(): string { return "ok"; } }'
    dep.write_text(saved)

    def query(folder=a, *extra):
        return run("editor", folder / "main.nx", "diagnostics", 0, *extra)

    ok = query()
    assert ok[0] == 0, ok
    bad = query(b)
    assert bad[0] == 1 and b"missing" in bad[1] and bytes(b / "other/main.nx") in bad[1], bad
    assert query() == ok
    overlay = a / "overlay"
    for text in [saved, saved.replace('"ok"', 'missing'), "class Item {", saved]:
        overlay.write_text(text)
        assert (query(a, dep, overlay)[0] == 0) == (text == saved)
        assert dep.read_text() == saved
        for mode in ("inspect", "complete", "call"):
            run("editor", main, mode, main.read_text().index("text"), dep, overlay)
    dep.write_text(saved.replace('"ok"', "missing"))
    assert query()[0] == 1
    assert query(a, dep, overlay)[0] == 0
    dep.write_text(overlay.read_text())
    assert query() == ok
    dep.unlink()
    assert query()[0] != 0
    dep.write_text(saved)
    assert query() == ok
    manifest = a / "naxus.toml"
    config = manifest.read_text()
    manifest.write_text(config.replace('"main.nx"', '"other/main.nx"'))
    assert query()[0] == 1
    manifest.write_text(config)
    assert query() == ok


def once(sdk, *args):
    p = subprocess.run([sdk / "bin/naxus", *map(str, args)], capture_output=True, timeout=30)
    return p.returncode, p.stdout


class Session:
    def __init__(self, sdk, *flags, cwd=None):
        self.process = subprocess.Popen([sdk / "bin/naxus-daemon", *flags], cwd=cwd,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.seq = 0

    def run(self, *args):
        self.seq += 1
        rev = self.seq + 100
        frame = f"NX1 {self.seq} {rev} {len(args)}\n".encode()
        self.process.stdin.write(frame + b"".join(str(a).encode() + b"\0" for a in args))
        self.process.stdin.flush()
        output = bytearray()
        while True:
            line = self.process.stdout.readline()
            assert line, (self.process.poll(), args, output)
            data, end, trailer = line.partition(b"\0")
            output.extend(data)
            if end:
                version, seq, revision, code, self.hits, self.misses = trailer.split()
                assert (version, int(seq), int(revision)) == (b"NX1", self.seq, rev)
                return int(code), bytes(output)

    def close(self):
        self.process.stdin.close()
        assert self.process.wait(timeout=5) == 0
        self.process.stdout.close()


def recovery(sdk, root):
    # Only the disposable test bundle has a failing launcher. The next spawn
    # execs the real daemon. A missing fallback or permanent disable fails.
    binary = root / "bin"
    binary.mkdir()
    shutil.copy2(sdk / "bin/naxus-lsp", binary)
    for name in ("naxus", "naxus-editor"):
        (binary / name).symlink_to(sdk / "bin" / name)
    for name in ("packages", "lib"):
        (root / name).symlink_to(sdk / name)
    daemon = binary / "naxus-daemon"
    daemon.write_text("""#!/bin/sh
dir=${0%/*}
echo started >> "$dir/starts"
if [ ! -f "$dir/failed" ]; then
    touch "$dir/failed"
    exit 1
fi
exec "$dir/real" "$@"
""")
    daemon.chmod(0o700)
    (binary / "real").symlink_to(sdk / "bin/naxus-daemon")
    script = Path(__file__).resolve().parents[3] / "tools/lsp/scripts/test-lsp.py"
    subprocess.run([sys.executable, script, binary / "naxus-lsp", root],
                   env={**os.environ, "NAXUS_DAEMON": "reuse"}, check=True, timeout=60)
    assert len((binary / "starts").read_text().splitlines()) >= 2


def diagnostic_cache(sdk, root):
    main = root / "main.nx"
    source = "class App { run() { return missing; } }"
    main.write_text(source)
    worker = Session(sdk, "--reuse", "--cli", cwd=root)
    try:
        request = ("editor", main, "diagnostics", 0)
        expected = once(sdk, *request)
        assert expected[0] == 1 and b"missing" in expected[1], expected
        for hits in (0, 1):
            assert worker.run(*request) == expected
            assert (int(worker.hits), int(worker.misses)) == (hits, 1 - hits)
        main.write_text("class App {")
        failed = once(sdk, *request)
        assert failed[0] == 1 and worker.run(*request) == failed
        assert (int(worker.hits), int(worker.misses)) == (0, 0)
        main.write_text(source)
        assert worker.run(*request) == expected
        assert (int(worker.hits), int(worker.misses)) == (0, 1)
    finally:
        worker.close()


def generation(sdk, root):
    main = root / "main.nx"
    main.write_text('class App { run() { return "ok"; } }')
    worker = Session(sdk, "--reuse")
    for i in range(257):
        assert worker.run("editor", main, "diagnostics", 0)[0] == 0
        assert int(worker.misses) == int(i in (0, 256)), i
    worker.close()


def check(sdk):
    for flags in [[], ["--reuse"]]:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            session = Session(sdk, *flags, "--cli", cwd=root)

            def compare(*args):
                expected = once(sdk, *args)
                actual = session.run(*args)
                assert expected == actual, (args, expected, actual)
                return actual

            edits(root, compare)
            main = root / "a/main.nx"
            pos = main.read_text().index("text")
            for mode in ["inspect", "complete", "call", "diagnostics"]:
                compare("editor", main, mode, pos)
            assert int(session.hits) == (2 if flags else 0)
            compare("check", main)
            ir = root / "main.ll"
            assert once(sdk, "compile", main, "-o", ir)[0] == 0
            saved = ir.read_bytes()
            ir.unlink()
            assert session.run("compile", main, "-o", ir)[0] == 0 and ir.read_bytes() == saved
            main.write_text("class App { run() { return missing; } }")
            assert session.run("compile", main, "-o", ir)[0] == 1 and ir.read_bytes() == saved
            session.close()
            project = root / "a"
            session = Session(sdk, *flags, "--cli", cwd=project)

            for value in (3, 5):
                main.write_text(f'class App {{ run() {{ return "{value}"; }} }}')
                result = session.run("build")
                assert result[0] == 0, result
                assert subprocess.check_output([project / "out/debug/sample"]).strip() == str(value).encode()
            session.close()
    for frame in [b"NX1 1 1 1\neditor\0NX1 1 2 1\neditor\0", b"NX2 1 0 1\neditor\0", b"NX1 1 0 1\nbuild\0", b"NX1 1 1 1\nedit"]:
        p = subprocess.run([sdk / "bin/naxus-daemon"], input=frame, capture_output=True, timeout=5)
        assert p.returncode == 2
    largest = b"18446744073709551615"
    frame = b"NX1 " + largest + b" " + largest + b" 1\neditor\0"
    result = subprocess.run([sdk / "bin/naxus-daemon"], input=frame, capture_output=True, timeout=5)
    assert result.returncode == 0 and b"\0NX1 " + largest + b" " + largest + b" " in result.stdout, result
    for invalid in (b"NX1 18446744073709551616 1 1\neditor\0", b"NX1 1 0 4097\n",
                    b"NX1 1 0 2\neditor\0\xff\0", b"NX1 1 0 1\n" + b"x" * 1048576 + b"\0"):
        result = subprocess.run([sdk / "bin/naxus-daemon"], input=invalid, capture_output=True, timeout=5)
        assert result.returncode == 2 and b"\0NX1" not in result.stdout, result
    with TemporaryDirectory() as tmp:
        diagnostic_cache(sdk, Path(tmp).resolve())
        generation(sdk, Path(tmp).resolve())
        recovery(sdk, Path(tmp).resolve())
    print("daemon parity, isolation, recovery, CLI outputs, framing and EOF passed")


if __name__ == "__main__":
    signal.alarm(120)
    os.environ.pop("NAXUS_SDK", None)
    sdk = Path(sys.argv[1]).resolve()
    method_recovery.check(sdk)
    check(sdk)
