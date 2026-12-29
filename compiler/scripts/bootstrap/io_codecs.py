"""Compare checked text requirements, actual link inputs and observable results."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
NAMES = ("Utf8", "Utf16Le", "Utf16Be", "Cp932")
CODECS = ("utf-8", "utf-16le", "utf-16be", "cp932")
BOM = (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff", b"")
INVALID = ((b"\xc0\xaf", b"\xed\xa0\x80", b"\xf0\x90"),
           (b"\xfe\xff", b"\x00", b"\x00\xdc"),
           (b"\xff\xfe", b"\x00", b"\xd8\x00"), (b"\x81", b"\x81\x20"))
IMPORTS = """import { Files } from '@naxus/io/files';
import { TextEncoding } from '@naxus/io/text-encoding';
"""
CHOOSE = """choose(n: int): TextEncoding {
    if (n == 1) { return TextEncoding.Utf16Le; }
    if (n == 2) { return TextEncoding.Utf16Be; }
    if (n == 3) { return TextEncoding.Cp932; }
    return TextEncoding.Utf8;
  }"""

def memory_source(name):
    imports = """import { TextConversion } from '@naxus/io/text-conversion';
import { TextEncoding } from '@naxus/io/text-encoding';
"""
    ctor = "private codec: TextConversion"
    methods = setup = ""
    encoding = "TextEncoding." + name[6:]
    if name == "memory":
        imports += "import { Process } from '@naxus/process/process';\n"
        ctor += ", private process: Process"
        methods = CHOOSE
        setup = "let args = this.process.args(); let encoding = this.choose(args.length());"
        encoding = "encoding"
    return imports + f"""class App {{
  constructor({ctor}) {{}}
  {methods}
  run() {{
    {setup}
    let bytes = this.codec.encode("記事", {encoding});
    match (bytes.read()) {{
      .Data(chunk) => {{ console.log(this.codec.decode(chunk.data.slice(0, chunk.size), {encoding})); }}
      .Eof => {{ return 1.0; }}
    }}
    return 0.0;
  }}
}}"""


def source(name):
    if name == "plain":
        return "class App { run() { return 0.0; } }"
    if name.startswith("memory"):
        return memory_source(name)
    if name == "copy":
        return (ROOT / "examples/io/main.nx").read_text()
    ctor = "private files: Files"
    imports = IMPORTS
    methods = ""
    if name == "dead":
        methods = 'unused(): void { this.files.readText("missing", TextEncoding.Cp932); }'
        body = ""
    elif name == "atomic":
        body = 'this.files.replaceText("saved", "記事", TextEncoding.Cp932);'
    elif name == "replace":
        body = 'this.files.replaceText("saved", "𐐀", TextEncoding.Cp932);'
    elif name == "open":
        body = 'let reader = this.files.openRead("input"); reader.close();'
    else:
        setup = ""
        if name in ("dynamic", "pair", "unknown"):
            imports += "import { Process } from '@naxus/process/process';\n"
            ctor += ", private process: Process"
            setup = "let args = this.process.args();"
            if name == "unknown":
                imports += "import { IoFile, nx_io_open_text } from '@naxus/io/io-ffi';\n"
                imports += "import { TextReader } from '@naxus/io/text-reader';\n"
                return imports + "class App { constructor(" + ctor + ") {} run() {" + setup + """
    let reader = new TextReader { handle: nx_io_open_text("input", args.length()) };
    reader.check("openText");
    console.log(reader.readAll());
    reader.close();
    return 0.0;
  }
}"""
            if name == "dynamic":
                methods = CHOOSE
                setup += "let encoding = this.choose(args.length());"
            else:
                setup += "let encoding = TextEncoding.Utf8; if (args.length() > 0) { encoding = TextEncoding.Cp932; }"
            argument = ", encoding"
        else:
            argument = "" if name == "default" else ", TextEncoding." + name
        body = setup + f"""
    let text = this.files.readText("input"{argument});
    this.files.writeText("output", text{argument});
    this.files.replaceText("saved", text{argument});
    let reader = this.files.openText("input"{argument});
    let more = true;
    for (; more; ) {{
      match (reader.readLine()) {{
        .Line(line) => {{ console.log(line); }}
        .Eof => {{ more = false; }}
      }}
    }}
    reader.close();
    """
    return imports + "class App { constructor(" + ctor + ") {} " + methods + " run() {" + body + " return 0.0; } }"


def inspect(dest, trace, selected, archive, release, swapped=False, case=None):
    case = case or dest.parent.name
    lines = [line.split("\t") for line in trace.splitlines() if line.startswith("link\t")]
    assert len(lines) == 1, trace
    args = [Path(a).name for a in lines[0]]
    binary = dest / "naxus"
    symbols = subprocess.check_output(["nm", binary], text=True)
    calls = subprocess.check_output(["nm", "-u", dest / "main.o"], text=True)
    deps = subprocess.check_output(["otool", "-L", binary], text=True)
    ir = (dest / "main.ll").read_text()
    files = case not in ("plain", "dead")
    host = "libnaxus_host" + (".a" if release else "_debug.a")
    assert (host in args) == (archive and files), (dest, args)
    text_io = files and case not in ("open", "copy")
    assert ("naxus_io_binary.c" in args) == (files and not archive), (dest, args)
    assert ("naxus_io_text.c" in args) == (text_io and not archive), (dest, args)
    if not text_io:
        assert not any(s in symbols for s in ("_nx_io_text", "_nx_io_write_text", "_nx_io_decode")), dest
    assert ("_nx_io_release" in symbols) == files, dest
    assert "_nx_bootstrap_" not in symbols, dest
    for i in (1, 2, 3):
        label = NAMES[i].lower()
        symbol = "nx_codec_" + label
        active = i in selected
        for text in (ir, calls, symbols):
            assert (symbol in text) == active, (dest, symbol, selected, args)
        assert (f"naxus_{label}_iconv.c" in args) == (active and not (swapped and i == 3)), (dest, args)
    iconv = bool(set(selected) - ({0, 3} if swapped else {0}))
    assert args.count("-liconv") == int(iconv), (dest, args)
    assert ("_iconv_open" in symbols) == ("libiconv" in deps) == iconv, (dest, deps)
    assert ("fault.o" in args) == swapped, (dest, args)
    if case in ("atomic", "Utf16Le", "Utf16Be"):
        # Keep the real plan, substituting only the syscall interposer.
        link = lines[0][1:]
        assert link[0] == "/usr/bin/clang" and link[-2:] == ["-o", str(binary)], link
        rest = [a for a in link[1:-2] if Path(a).name not in ("naxus_io_binary.c", "naxus_io_text.c")]
        subprocess.run([link[0], ROOT / "scripts/io/track-io.c", *rest, "-o", dest / "tracked"], check=True)


def tracked(dest, fault, output=b"", failure=False):
    p = subprocess.run([dest / "tracked"], cwd=dest, capture_output=True, timeout=15,
                       env=dict(os.environ, IO_FAULT=fault))
    assert p.returncode == int(failure) and p.stdout == output, (fault, p)
    assert b"descriptors=0" in p.stderr and (b"unhandled error" in p.stderr) == failure, p
    assert not list(dest.glob(".naxus-*")), dest


def build(folder, sdk, driver, release, archive, selected, *, swapped=False, fail=False):
    dest = folder / ("missing" if fail else "swapped" if swapped else "out")
    run = subprocess.run([driver, "build", folder / "main.nx", sdk, dest, *(["--release"] if release else [])],
                         env=dict(os.environ, NAXUS_BOOTSTRAP_TRACE="1"), capture_output=True, text=True, timeout=60)
    if fail:
        assert run.returncode and "invalid SDK runtime provider" in run.stdout and "link\t" not in run.stderr, run
        return
    assert run.returncode == 0, (folder, run.stdout, run.stderr)
    inspect(dest, run.stderr, selected, archive, release, swapped)
    return dest


def execute(dest, args=(), output=b"", failure=False):
    p = subprocess.run([dest / "naxus", *args], cwd=dest, capture_output=True, timeout=10)
    assert p.returncode == int(failure) and p.stdout == output, (dest, args, p)
    if failure:
        assert b"unhandled error" in p.stderr, p
    else:
        assert not p.stderr, p
    assert not list(dest.glob(".naxus-*")), dest


def exercise(dest, name, i):
    args = ["x"] * i if name in ("dynamic", "pair", "unknown") else []
    word = "記事" if i == 3 else "上𐐀"
    # Split a surrogate pair or a multibyte character across 4096 bytes.
    lead = "x" * (2045 if i in (1, 2) else 4095 if i == 3 else 4092)
    value = lead + word + "\0\r\n\n" + word
    raw = value.encode(CODECS[i])
    data, output, saved = [dest / f for f in ("input", "output", "saved")]
    data.write_bytes(BOM[i] + raw)
    if name == "unknown":
        execute(dest, args, (value + "\n").encode())
        return
    saved.write_bytes(b"old")
    execute(dest, args, (lead + word + "\0\n\n" + word + "\n").encode())
    assert output.read_bytes() == saved.read_bytes() == raw, (name, i)
    output.unlink()
    if name in ("Utf16Le", "Utf16Be"):
        tracked(dest, "short", (lead + word + "\0\n\n" + word + "\n").encode())
        assert output.read_bytes() == saved.read_bytes() == raw
        output.unlink()
    for prefix, remaining in [(b"", b""), (BOM[i], b""), (BOM[i] * 2, BOM[i])]:
        data.write_bytes(prefix)
        execute(dest, args, b"\xef\xbb\xbf\n" if remaining else b"")
        assert output.read_bytes() == saved.read_bytes() == remaining, (name, i)
        output.unlink()
    for bad in INVALID[i]:
        data.write_bytes(bad)
        saved.write_bytes(b"old")
        execute(dest, args, failure=True)
        assert not output.exists() and saved.read_bytes() == b"old", (name, i)


def verify(tmp, sdk, *, copy_checked=False):
    driver = sdk / "bin/naxus-compiler"
    for archive in (True, False):
        root = tmp / ("archive" if archive else "source")
        (root / "lib").mkdir(parents=True)
        (root / "packages").symlink_to(sdk / "packages")
        for item in (sdk / "lib").iterdir():
            if item.name == "libnaxus_llvm.dylib" or (archive and item.suffix == ".a"):
                (root / "lib" / item.name).symlink_to(item)
        runtime = root / "runtime"
        shutil.copytree(sdk / "runtime", runtime)
        record = runtime / "naxus_cp932.txt"
        original = record.read_bytes()
        # Test-only fault injection. No second implementation of conversion.
        subprocess.run(["/usr/bin/clang", "-x", "c", "-I", runtime, "-c", "-", "-o", runtime / "fault.o"],
                       input=b'#include "naxus_text.h"\nint64_t nx_codec_cp932(int64_t e,const char *s,int64_t n,char *d,int64_t c){return -1;}\n',
                       check=True)
        for release in (False, True):
            work = root / ("release" if release else "debug")
            cases = {"plain": (), "dead": (), "open": (), "copy": (), "default": (0,),
                     **{name: (i,) for i, name in enumerate(NAMES)},
                     "pair": (0, 3), "dynamic": range(4), "unknown": range(4), "replace": (3,), "atomic": (3,),
                     "memory": range(4)}
            if copy_checked:
                del cases["copy"]
            if not release:
                cases.update({"memory" + name: (i,) for i, name in enumerate(NAMES)})
            for name, choices in cases.items():
                folder = work / name
                folder.mkdir(parents=True)
                (folder / "main.nx").write_text(source(name))
                dest = build(folder, root, driver, release, archive, choices)
                if name == "open":
                    (dest / "input").write_bytes(b"x")
                if name == "copy":
                    (dest / "packet.bin").write_bytes(bytes(range(256)) * 17)
                if name == "atomic":
                    saved = dest / "saved"
                    execute(dest)
                    assert saved.read_bytes() == "記事".encode("cp932")
                    for fault in ("zero", "write", "close", "short"):
                        saved.write_bytes(b"original")
                        tracked(dest, fault, failure=fault != "short")
                        assert saved.read_bytes() == ("記事".encode("cp932") if fault == "short" else b"original")
                elif name == "replace":
                    saved = dest / "saved"
                    saved.write_bytes(b"original")
                    execute(dest, failure=True)
                    assert saved.read_bytes() == b"original"
                elif name == "memory":
                    for i in choices:
                        execute(dest, ["x"] * i, "記事\n".encode())
                elif name.startswith("memory"):
                    execute(dest, output="記事\n".encode())
                elif choices:
                    for i in choices:
                        exercise(dest, name, i)
                else:
                    execute(dest)
                    if name == "copy":
                        assert (dest / "copy.bin").read_bytes() == (dest / "packet.bin").read_bytes()
            record.unlink()
            build(work / "Cp932", root, driver, release, archive, (3,), fail=True)
            # A missing, unused provider must not affect a UTF-8 program.
            unused = work / "no-cp932"
            unused.mkdir()
            (unused / "main.nx").write_text(source("Utf8"))
            build(unused, root, driver, release, archive, (0,))
            record.write_text("object fault\n")
            for name in ("Cp932", "dynamic"):
                folder = work / name
                dest = build(folder, root, driver, release, archive, cases[name], swapped=True)
                for file in ("main.ll", "main.o"):
                    assert (dest / file).read_bytes() == (folder / "out" / file).read_bytes()
                (dest / "input").write_bytes(b"abc")
                execute(dest, ["x"] * (3 if name == "dynamic" else 0), failure=True)
                if name == "dynamic":
                    exercise(dest, name, 1)
            record.write_bytes(original)
            print(work, "codec inputs, symbols, dependencies, bytes, errors and provider replacement OK", flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        verify(Path(temp).resolve(), Path(sys.argv[1]).resolve())
