"""Check fixed array value semantics, I/O and native code growth on macOS."""
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).with_name("fixtures") / "array-results"
SDK = Path(sys.argv[1]).resolve()
COMPILER = SDK / "bin/naxus-compiler"


def build(src, dest, flags):
    subprocess.run([COMPILER, "build", src / "main.nx", SDK, dest, *flags], timeout=90, check=True)
    return dest / "naxus"


def run(program, expected=b"", status=0):
    result = subprocess.run([program], cwd=program.parent, capture_output=True, timeout=10)
    assert (result.returncode, result.stdout) == (status, expected), (program, result)
    if status:
        assert b"unhandled error" in result.stderr, result


def reject(entry, message):
    result = subprocess.run([COMPILER, "check", entry, SDK / "packages"], capture_output=True, timeout=15)
    assert result.returncode == 1 and message in result.stdout + result.stderr, result


def text(path):
    sizes = subprocess.check_output(["/usr/bin/size", "-m", path], text=True)
    return int(re.search(r"Section (?:__text|\(__TEXT, __text\)): (\d+)", sizes).group(1))


def growth(dest):
    # Only the unlinked control changes the array extent and read capacity.
    # Build both with the same backend. Never run the altered module.
    ir = (dest / "main.ll").read_text()
    assert "[4096 x i8]" in ir and re.search(r"call void @nx_io_read\(ptr [^,]+, i64 4096,", ir)
    sizes = []
    for n in (64, 4096):
        control = ir.replace("[4096 x i8]", f"[{n} x i8]")
        control = re.sub(r"(call void @nx_io_read\(ptr [^,]+, i64 )4096,", rf"\g<1>{n},", control)
        obj = dest / f"control-{n}.o"
        subprocess.run(["/usr/bin/clang", "-Wno-override-module", "-x", "ir", "-O2",
                        "-c", "-", "-o", obj], input=control, text=True, timeout=90, check=True)
        sizes.append(text(obj))
    native = text(dest / "main.o")
    linked = text(dest / "naxus")
    print(dest.name, "control 64/4096, SDK object, executable", *sizes, native, linked)
    # Allow alignment, inlining and backend differences, but not a sequence
    # of even one extra arm64 instruction per byte of payload.
    assert sizes[1] <= sizes[0] + 4096, sizes
    assert native <= sizes[0] + 8192, (native, sizes)


def verify(work, flags):
    io = build(ROOT / "examples/io", work / "io", flags)
    once = build(FIXTURES / "once", work / "once", flags)
    repeated = build(FIXTURES / "repeated", work / "repeated", flags)
    expected = b"42\n17\n31\n29\n31\n19\n37\nend\n23\n0\n13\n21\n0\n"
    small = work / "small"
    small.mkdir()
    for file in FIXTURES.glob("*.nx"):
        (small / file.name).write_text(file.read_text().replace("4096", "13").replace("4095", "12"))
    run(build(small, work / "small-out", flags), expected)
    run(build(FIXTURES, work / "plain", flags), expected)
    for n in (0, 1, 4095, 4096, 4097, 8192, 8197):
        packet = bytes((i * 37 + i // 4096) % 256 for i in range(n))
        for app in (io, once):
            (app.parent / "packet.bin").write_bytes(packet)
        run(io)
        assert (io.parent / "copy.bin").read_bytes() == packet, n
        (io.parent / "copy.bin").unlink()  # Files.openWrite requires a fresh destination.
        run(once, f"{min(n, 4096)}\n".encode() if n else b"eof\n")
    (repeated.parent / "packet.bin").write_bytes(b"A" * 4095 + b"BC")
    run(repeated, b"eof\neof\n65\n66\n67\n0\n")
    packet = once.parent / "packet.bin"
    packet.unlink()
    packet.mkdir()  # open succeeds on macOS, read fails with EISDIR.
    run(once, status=1)
    if flags:
        growth(io.parent)
        growth(once.parent)

        # Imported but unused array results need no extra stack slots.
        unused = work / "open"
        unused.mkdir()
        (unused / "main.nx").write_text("""import { Files } from '@naxus/io/files';
class App {
  constructor(private files: Files) {}
  run() {
    let reader = this.files.openRead("packet.bin");
    reader.close();
    return 0.0;
  }
}
""")
        opened = build(unused, work / "open-out", flags)
        (opened.parent / "packet.bin").write_bytes(b"")
        run(opened)
        ir = (opened.parent / "main.ll").read_text()
        assert not re.search(r"%buffer[0-9]+ = alloca %row\.(ByteChunk|ChunkRead)\b", ir)
    print(work.name, "fixed arrays, independent copies, chunk boundaries, EOF and read failure OK")


with TemporaryDirectory() as folder:
    top = Path(folder)
    for profile, flags in (("debug", []), ("release", ["--release"])):
        work = top / profile
        work.mkdir()
        verify(work, flags)
    bad = top / "main.nx"
    for write in ("a[0] = u8(1);", "let p = &mut a;", "let p = &mut a[0];"):
        bad.write_text("class App { change(a: Array<u8, 8>): void { " + write + " } run() { return 0.0; } }")
        reject(bad, b"array parameter is read-only")
    (top / "box.nx").write_text("struct Box { data: Array<u8, 13>; text: string; }")
    (top / "choice.nx").write_text("import { Box } from './box.nx';\nenum Choice { End; Some(Box); }")
    bad.write_text("import { Choice } from './choice.nx';\nclass App { run() { let c = Choice.End; return 0.0; } }")
    reject(bad, b"unsupported enum payload Choice")
