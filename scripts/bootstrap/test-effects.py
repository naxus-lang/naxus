"""Exercise handler dispatch and owned extern handles in generated programs."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument
from fixtures_support import copy_diagnostic

ROOT = Path(__file__).resolve().parents[2]
STAGE0 = ROOT / "target/debug/naxus"
PARSER = ROOT / "naxus-compiler/src"
FIXTURES = Path(__file__).parent / "fixtures"
CLANG = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]


def build(folder, profile, io):
    ir = folder / (profile + ".ll")
    ir.unlink(missing_ok=True)
    entry = folder / "main.nx"
    compiler = ROOT / "naxus-compiler/out" / profile / "naxus"
    command = ([STAGE0, "compile", entry, "-o", ir] if profile == "rust"
               else [compiler, "compile", entry, ROOT / "packages", ir])
    subprocess.run(command, check=True, timeout=30, stdout=subprocess.DEVNULL)
    subprocess.run(["llvm-as", ir, "-o", "/dev/null"], check=True)
    runtime = ["runtime/naxus_rt.c", "runtime/naxus_list.c"]
    if folder.name in ("argv", "nested"):
        runtime.append("runtime/naxus_process.c")
    if io:
        runtime.append("scripts/io/track-io.c")
        if sys.platform == "darwin":
            runtime.append("-liconv")
    flags = ["-O2" if profile == "release" else "-O0"]
    if profile == "debug":
        instrument(ir)
        flags.extend(["-fsanitize=address", "-include", "scripts/track-alloc.h", "scripts/track-alloc.c"])
    binary = folder / profile
    subprocess.run([*CLANG, "-Wno-override-module", *flags, ir, *runtime, "-o", binary], check=True)
    return binary


def check(folder, cases, io=False):
    for profile in ("rust", "debug", "release"):
        binary = build(folder, profile, io)
        for data, fault, code, stdout in cases:
            path = folder / "input.txt"
            if data is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(data)
            p = subprocess.run([binary], cwd=folder, env={**os.environ, "IO_FAULT": fault},
                               text=True, capture_output=True, timeout=10)
            lines = ["live=0"] if profile == "debug" else []
            if io:
                lines.append("descriptors=0")
            assert (p.returncode, p.stdout, sorted(p.stderr.splitlines())) == (code, stdout, sorted(lines)), p


def check_argv(folder):
    cases = [
        ([], 2, ""), (["other", "arg"], 3, ""),
        (["show", "a b", "日本語", ""], 4, "a b\n日本語\n\n"),
        (["show", *map(str, range(16))], 17, "".join(f"{n}\n" for n in range(16))),
    ]
    if folder.name == "nested":
        cases = [(["show", "a b", "日本語"], 10, "測定\n")]
    for profile in ("rust", "debug", "release"):
        binary = build(folder, profile, False)
        for args, code, output in cases:
            p = subprocess.run([binary, *args], text=True, capture_output=True, timeout=10)
            assert (p.returncode, p.stdout) == (code, output), p
            assert p.stderr == ("live=0\n" if profile == "debug" else ""), p


def check_returned(tmp):
    folder = fixture(tmp, "returned")
    for name in ("syntax-error.nx", "errors.nx"):
        copy_diagnostic(PARSER, name, folder)
    check(folder, [(b"ok", "", 0, ""), (None, "", 2, "openRead\ninput.txt\n"),
                   (b"ok", "denied", 2, "openRead\ninput.txt\n"),
                   (b"ok", "close", 2, "close\ninput.txt\n")], io=True)
    entry = folder / "main.nx"
    source = entry.read_text()
    entry.write_text(source.replace("reader.close();", "let moved = reader;"))
    check(folder, [(b"ok", "", 0, "")], io=True)
    entry.write_text(source.replace("reader.close();", 'let other = this.files.openRead("不在.txt");'))
    check(folder, [(b"ok", "", 2, "openRead\n不在.txt\n")], io=True)
    entry.write_text(source.replace("reader.close();", "let moved = reader; reader.close();"))
    reject(folder)
    entry.write_text(source.replace('let reader = this.files.openRead("input.txt");',
                                    'let reader = this.files.openText("input.txt");').replace(
        "reader.close();", """match (reader.readLine()) {
      .Line(text) => { console.log(text); }
      .Eof => { console.log("end"); }
    }
    reader.close();
    console.log(this.files.readText("input.txt"));"""))
    check(folder, [("日本語".encode(), "", 0, "日本語\n日本語\n"),
                   (b"", "", 0, "end\n\n"),
                   (b"abc", "read", 2, "readLine\ninput.txt\n")], io=True)


def check_directory(tmp):
    folder = fixture(tmp, "returned")
    for name in ("syntax-error.nx", "errors.nx"):
        copy_diagnostic(PARSER, name, folder)
    entry = folder / "main.nx"
    source = entry.read_text()
    entry.write_text(source[:source.index("    let reader")] + """    this.files.createDirectory("dir");
    this.files.writeText("dir/語.txt", "before");
    this.files.replaceText("dir/語.txt", "after");
    let entries = this.files.list("dir");
    if (entries[0].isFile) { console.log(entries[0].name); }
    console.log(this.files.readText("dir/語.txt"));
    return double(entries.length());
  }
}
""")
    for profile in ("rust", "debug", "release"):
        binary = build(folder, profile, True)
        work = folder / (profile + "-work")
        work.mkdir()
        result = subprocess.run([binary], cwd=work, capture_output=True, text=True, timeout=10)
        lines = ["descriptors=0"] + (["live=0"] if profile == "debug" else [])
        assert (result.returncode, result.stdout, sorted(result.stderr.splitlines())) == (
            1, "語.txt\nafter\n", lines), result
        assert (work / "dir/語.txt").read_bytes() == b"after"


def check_copy(tmp):
    folder = tmp / "copy"
    folder.mkdir()
    shutil.copy(ROOT / "examples/io/main.nx", folder)
    for profile in ("rust", "debug", "release"):
        binary = build(folder, profile, True)
        for size in (0, 1, 4095, 4096, 4097, 8451):
            data = (bytes(range(256)) * 34)[:size]
            (folder / "packet.bin").write_bytes(data)
            dest = folder / "copy.bin"
            dest.unlink(missing_ok=True)
            result = subprocess.run([binary], cwd=folder, capture_output=True, text=True, timeout=10)
            lines = ["descriptors=0"] + (["live=0"] if profile == "debug" else [])
            assert (result.returncode, result.stdout, sorted(result.stderr.splitlines())) == (0, "", lines), result
            assert dest.read_bytes() == data, (profile, size)


def reject(folder):
    for binary in (STAGE0, ROOT / "naxus-compiler/out/debug/naxus", ROOT / "naxus-compiler/out/release/naxus"):
        args = [] if binary == STAGE0 else [ROOT / "packages"]
        result = subprocess.run([binary, "check", folder / "main.nx", *args],
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 1, result


def fixture(tmp, name):
    folder = tmp / name
    shutil.copytree(FIXTURES / name, folder)
    return folder


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        check_returned(Path(tmp))
        check_copy(Path(tmp))
        check_directory(Path(tmp) / "directory")
        check_argv(fixture(Path(tmp), "argv"))
        nested = fixture(Path(tmp), "nested")
        check_argv(nested)
        entry = nested / "main.nx"
        entry.write_text(entry.read_text().replace('count("測定")', 'count(true)'))
        reject(nested)
        status = fixture(Path(tmp), "iostatus")
        for name in ("syntax-error.nx", "errors.nx"):
            copy_diagnostic(PARSER, name, status)
        check(status, [(None, "", 2, "read\n日本語.nx\n")])
        entry = status / "main.nx"
        entry.write_text(entry.read_text().replace("Cp932", "Utf16Be"))
        check(status, [(None, "", 2, "")])
        folder = fixture(Path(tmp), "interceptor")
        for name in ("syntax-error.nx", "errors.nx"):
            copy_diagnostic(PARSER, name, folder)
        check(folder, [(None, "", 1, "parse\n3\n")])
        error = folder / "errors.nx"
        error.write_text(error.read_text().replace("return 1.0;", "return 7.0;"))
        cursor = folder / "cursor.nx"
        cursor.write_text(cursor.read_text().replace("count > 160", "count == 159")
                          .replace('"parse"', '"構文"'))
        check(folder, [(None, "", 7, "構文\n5\n")])
        paths = fixture(Path(tmp), "paths")
        check(paths, [(None, "", 11, "日本語\nlast\n")])
        reader = fixture(Path(tmp), "reader")
        check(reader, [("日本語".encode(), "", 0, "日本語\n"), (None, "", 5, "\n"),
                       (b"abcdef", "short", 0, "abcdef\n")], io=True)
        # Never silently drop a resource or accept a call with the wrong ABI.
        method = reader / "reader.nx"
        good = method.read_text()
        for invalid in (good.replace("this.handle, false", "this.handle, 0"),
                        good.replace("let text =", "let copy = this.handle; let text ="),
                        good.replace("nx_io_close(this.handle)", "nx_io_close(1)")):
            method.write_text(invalid)
            reject(reader)
        print("handler overloads, recursive error payloads, native reads, cleanup and descriptors passed")
