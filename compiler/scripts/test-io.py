"""Compile and run M14 in isolated directories, checking OS and heap lifetimes separately."""
from pathlib import Path
from shutil import copytree
from subprocess import Popen, run
from time import monotonic, sleep
import errno
import struct
from tempfile import TemporaryDirectory
import os
import sys

from split_build import runtime_links

clang = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
compiler = "target/debug/naxus"
runtime = ["runtime/naxus_" + name + ".c" for name in ("rt", "map", "list", "json")]


def check_diagnostics(root):
    src = copytree("scripts/io", root / "reject")
    main, pair, ffi = src / "main.nx", src / "pair.nx", src / "test-ffi.nx"
    for path, before, after, expected in [
        (pair, "return test_id(this.first);", "return other_id(this.first);", "NativeHandle"),
        (pair, "return test_id(this.first);", "test_drop(this.first); return 0;", "直接呼び出せません"),
        (pair, "return test_id(this.first);", "let h = this.first; return 0;", "NativeHandle"),
        (pair, "return test_id(this.first);", "this.first = test_new(2); return 0;", "置き換え"),
        (pair, "return test_id(this.first);", "return test_id(test_new(2));", "NativeHandle"),
        (main, "let mode =", "let h = test_new(1); let mode =", "NativeHandle"),
        (main, "let mode =", "test_new(1); let mode =", "NativeHandle"),
        (main, "moved.id()", "pair.id()", "移動済み"),
        (ffi, "test_drop(probe: NativeHandle<Probe>", "test_drop(probe: native", "解放関数"),
        (ffi, "extern type Probe;", "extern type Other;", "解放関数"),
        (ffi, "test_case(): string", "test_case(): Slice<u8>", "未知の型"),
        (ffi, "test_case(): string", "test_case(): Array<int, 4>", "未知の型"),
        (ffi, "other_id(other: NativeHandle<Other>", "other_id(other: Slice<int>", "未知の型"),
    ]:
        original = path.read_text()
        assert before in original
        path.write_text(original.replace(before, after))
        for verb in ("check", "compile"):
            result = run([compiler, verb, main], text=True, capture_output=True)
            assert result.returncode == 1 and expected in result.stderr, (after, result)
        path.write_text(original)


def build(root, source, stack):
    ir = root / "main.ll"
    run([compiler, "compile", source, "-o", ir, *(["--di-stack"] if stack else [])], check=True)
    run(["llvm-as", ir, "-o", "/dev/null"], check=True)
    text = ir.read_text()
    if str(source).startswith("scripts"):
        assert "%obj.Pair = type { ptr, ptr }" in text
        assert "declare void @nx_io_read(ptr, i64, ptr)" in text
        assert "declare void @nx_io_write(ptr, ptr, i64)" in text
        assert "declare ptr @test_new(i64)" in text
        assert "load %ByteChunk," not in text and "store %ByteChunk zeroinitializer" not in text
    ir.write_text(text.replace("@malloc(", "@tracked_malloc(").replace("@free(", "@tracked_free("))
    for opt in ("-O0", "-O2"):
        exe = root / "test"
        run([*clang, opt, "-fsanitize=address", "-Wno-override-module", "-include", "scripts/track-alloc.h",
             ir, "scripts/track-alloc.c", "scripts/io/track-io.c", *runtime,
             *(item for item in runtime_links([ir])
               if str(item).endswith("_iconv.c") or item in ("-DNX_LEGACY_CODECS", "-liconv")),
             "-o", exe], check=True)
        yield exe.resolve()


def exercise(exe, mode, data=None, output=b"", code=0, fault="", files=None, expected=None, unhandled=False):
    with TemporaryDirectory(dir=exe.parent) as wd:
        d = Path(wd)
        if data is not None:
            (d / "input").write_bytes(data)
        for name, value in (files or {}).items():
            path = d / name
            if value is None:
                path.mkdir()
            elif isinstance(value, str):
                path.symlink_to(value)
            else:
                path.write_bytes(value)
        result = run([exe], cwd=d, capture_output=True, timeout=15,
                     env={**os.environ, "IO_CASE": mode, "IO_FAULT": fault})
        assert result.returncode == code and result.stdout == output, (mode, fault, result)
        messages = [b"descriptors=0", b"live=0"]
        if unhandled:
            messages.append(b"naxus: unhandled error")
        assert sorted(result.stderr.splitlines()) == messages, (mode, result)
        assert not list(d.glob(".naxus-*"))
        for name, value in (expected or {}).items():
            if value is None:
                assert (d / name).is_dir()
            else:
                assert (d / name).read_bytes() == value, (mode, name)


def check_api(exe):
    def error(mode, output, *args, **kwargs):
        exercise(exe, mode, *args, output=output, code=7, **kwargs)

    exercise(exe, "move", output=b"1\ndrop 2\ndrop 1\n")
    error("partial", b"drop 1\nopenText\nmissing\nmissing\nos\n")
    exercise(exe, "two", b"a\nb", b"a\na\nb\nb\n")
    exercise(exe, "tail", b"x", b"1\n0\n")
    error("closed", b"read\ninput\nclosed\n", b"")
    error("closedWriter", b"write\noutput\nclosed\n", expected={"output": b""})
    error("path", b"openText\nab\0cd\npath\n", b"ab\0cd", files={"ab": b""})
    error("round", b"openText\ninput\nmissing\nos\n")
    error("round", b"readText\ninput\nother\nos\n", b"abcdef", fault="read")
    error("round", b"close\ninput\nother\nos\n", b"abc", fault="close")
    error("parent", b"createDirectory\nabsent/dir\nmissing\nos\n")
    error("round", b"openText\ninput\ndenied\nos\n", b"x", fault="denied")
    exercise(exe, "mkdir", expected={"dir": None})
    error("mkdir", b"createDirectory\ndir\nexists\nos\n", files={"dir": None})
    exercise(exe, "list", files={"dir": None})
    listing = {"dir": None, "dir/記事": b"", "dir/z": None, "dir/A": "z", "dir/b": "absent"}
    exercise(exe, "list", files=listing, output="A\nlink\nb\nlink\nz\ndir\n記事\nfile\n".encode())
    error("list", b"list\ndir\nother\nos\n", files=listing, fault="list")
    error("replace", b"replaceText\noutput\nother\nos\n", files={"output": None}, expected={"output": None})
    original = {"output": b"old"}
    exercise(exe, "new", expected={"output": b"new"})
    error("new", b"writeText\noutput\nexists\nos\n", files=original, expected=original)
    for fault in ("zero", "write", "close"):
        error("replace", b"replaceText\noutput\nother\n" + (b"" if fault == "zero" else b"os\n"),
              files=original, expected=original, fault=fault)
    error("replacecp", b"replaceText\noutput\nencoding\nos\n", files=original, expected=original)
    for suffix, encoding, bom in [
        ("", "utf-8", b"\xef\xbb\xbf"), ("le", "utf-16-le", b"\xff\xfe"),
        ("be", "utf-16-be", b"\xfe\xff"), ("cp", "cp932", b""),
    ]:
        word = "記事" if suffix == "cp" else "A日𐐀"
        text = word + "\0\r\n\n" + word
        raw = text.encode(encoding)
        exercise(exe, "round" + suffix, bom + raw, text.encode() + b"\n", fault="short",
                 expected={"output": raw})
        exercise(exe, "round" + suffix, b"", b"\n", expected={"output": b""})
        exercise(exe, "lines" + suffix, bom, fault="short")
        for tail in ("", "\n"):
            exercise(exe, "lines" + suffix, bom + (text + tail).encode(encoding),
                     (">" + word + "\0\n>\n>" + word + "\n").encode(), fault="short")
        if suffix != "cp":
            exercise(exe, "replace" + suffix, files=original, expected={"output": word.encode(encoding)})
    for data, enc in [(b"\xf0\x90", ""), (b"\xc0\xaf", ""), (b"\xed\xa0\x80", ""),
                      (b"\xff\xfe", "be"), (b"\xfe\xff", "le"), (b"\x01", "le"),
                      (b"\xd8\x00", "be"), (b"\x00\xdc", "le"), (b"\x81", "cp")]:
        # An explicit runtime check has osCode 0. iconv may supply EILSEQ or EINVAL.
        os_code = enc and data not in (b"\xff\xfe", b"\xfe\xff")
        error("lines" + enc, b"readLine\ninput\nencoding\n" + (b"os\n" if os_code else b""),
              data, fault="short")
    line = b"x" * 4095 + "𐐀".encode() + b"x" * 8192
    exercise(exe, "lines", line + b"\r\n\r", b">" + line + b"\n>\r\n")


def check_fallback(exe):
    exercise(exe, "fallback", files={"input.txt": b"primary"}, output=b"primary\ncontinued\n")
    exercise(exe, "fallback", files={"default.txt": b"fallback"}, output=b"fallback\ncontinued\n")
    for files in ({}, {"input.txt": b"\xff", "default.txt": b"never"}):
        exercise(exe, "fallback", files=files, code=1, unhandled=True)


def check_pcm(exe):
    samples = [-1, 0, 120, -512, 32767, -32768]
    data = struct.pack("<6h", *samples)
    exercise(exe, "pcm", files={"audio.pcm": data}, output=b"6\n32768\n", fault="short")
    exercise(exe, "pcm", files={"audio.pcm": data * 400}, output=b"2400\n32768\n")
    exercise(exe, "pcm", files={"audio.pcm": data[:-1]}, code=1, unhandled=True)


def check_fifo(exe):
    # Wait for each fragment to reach the file before sending the next.
    # A reader waiting to fill 4096 bytes or treating a short read as EOF fails.
    with TemporaryDirectory(dir=exe.parent) as wd:
        pipe, copy = Path(wd) / "packet.bin", Path(wd) / "copy.bin"
        os.mkfifo(pipe)
        with Popen([exe], cwd=wd, stdout=-1, stderr=-1) as child:
            deadline = monotonic() + 10
            def wait():
                assert child.poll() is None and monotonic() < deadline, "FIFO stalled or closed early"
                sleep(0.01)
            try:
                while True:
                    try:
                        fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)
                        break
                    except OSError as error:
                        if error.errno != errno.ENXIO:
                            raise
                        wait()
                received = b""
                with os.fdopen(fd, "wb", buffering=0) as writer:
                    for fragment in [b"x", b"\x00\xff", bytes(range(251)), b"tail"]:
                        assert writer.write(fragment) == len(fragment)
                        received += fragment
                        while not copy.exists() or copy.stat().st_size < len(received):
                            wait()
                        assert copy.read_bytes() == received
                out, err = child.communicate(timeout=10)
                assert child.returncode == 0 and not out and copy.read_bytes() == received
                assert sorted(err.splitlines()) == [b"descriptors=0", b"live=0"], err
            finally:
                if child.poll() is None:
                    child.kill()


def check_copy(exe):
    check_fifo(exe)
    for n in (0, 1, 4095, 4096, 4097, 4096 * 1024 + 33):
        data = (bytes(range(256)) * (n // 256 + 1))[:n]
        exercise(exe, "copy", files={"packet.bin": data}, expected={"copy.bin": data})
    data = b"a\0\xff" * 27
    exercise(exe, "copy", files={"packet.bin": data}, expected={"copy.bin": data}, fault="short")


def check_mini(exe):
    for source, output, code in [
        (None, b"openText\ninput.nx\n", 2),
        (b"let x = 1 + 2;", b"x = 1 + 2\n", 0),
        (b"let foo7=12+34;\r\n", b"foo7 = 12 + 34\n", 0),
        (b"let x = 1 + ;", b"syntax error at\n12\n", 1),
        (b"let x = 1 ? 2;", b"syntax error at\n10\n", 1),
    ]:
        exercise(exe, "mini", output=output, code=code, files={"input.nx": source} if source else {})


def compare_tokens(root):
    folder = copytree("examples/compiler-mini", root / "mini")
    main = folder / "file/main.nx"
    main.write_text(main.read_text().replace("let tree =", """
    let reference = this.lexer.tokenize("let x = 1 + 2;");
    if (tokens.length() != reference.length()) { return 3.0; }
    for (let i = 0; i < reference.length(); i = i + 1) {
      if (tokens[i].kind != reference[i].kind) { return 4.0; }
      if (tokens[i].text != reference[i].text) { return 5.0; }
      if (tokens[i].offset != reference[i].offset) { return 6.0; }
    }
    let tree ="""))
    for exe in build(root, main, False):
        exercise(exe, "tokens", files={"input.nx": b"let x = 1 + 2;"}, output=b"x = 1 + 2\n")


with TemporaryDirectory(dir="out") as work:
    root = Path(work)
    check_diagnostics(root)
    compare_tokens(root)
    for source, test in [("scripts/io/main.nx", check_api), ("examples/io/main.nx", check_copy),
                         ("examples/io/fallback/main.nx", check_fallback),
                         ("examples/io/pcm/main.nx", check_pcm),
                         ("examples/compiler-mini/file/main.nx", check_mini)]:
        for stack in (False, True):
            for exe in build(root, source, stack):
                test(exe)
        print(source, "arena/stack, O0/O2, ASan, descriptors=0, live=0", flush=True)
