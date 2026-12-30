"""Compile the private LP64 text storage with only the shared byte primitives."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from list_member import CC, ROOT, SOURCE as MEMORY, bridge, lowering

EXPORTS = {
    "text_open": ("p", "open"),
    "text_close": ("vp", "close"),
    "text_create": ("ppw", "create"),
    "text_duplicate": ("ppp", "duplicate"),
    "text_join": ("pppp", "join"),
    "text_take": ("pp", "take"),
    "text_release": ("vpp", "release"),
}

# Adapt implicit parameter ownership to the same Naxus storage being tested.
# The caller of cut owns only a non-null result. A failed copy returns null.
SLICE = """define ptr @text_cut(ptr %view, i64 %start, i64 %end) {
  %error = alloca { i1, ptr, i64, i32, i1 }
  store i1 false, ptr %error
  %r = call i64 @OwnedSlice.cut$.string.i64.i64(ptr null, ptr %view, i64 %start, i64 %end, ptr %error)
  %failed = load i1, ptr %error
  %result = inttoptr i64 %r to ptr
  %owner = select i1 %failed, ptr null, ptr %result
  ret ptr %owner
}
"""

READERS = {
    "nx_view_measure": ("StringPositions.sliceSize$.string.i64.i64", "i64", 2, ""),
    "nx_view_seek": ("StringPositions.seek$.string.i64.boolean", "i64", 1, ", i1 false"),
    "nx_view_scalar": ("StringScalar.read$.string.i64", "i32", 1, ""),
}


def bind_readers(ir):
    # Adapt only the view and the hidden parameters. Each destination
    # below is checked for a closed graph of non-owning readers.
    for symbol, (method, ty, count, extra) in READERS.items():
        declaration = f"declare {ty} @{symbol}(i64" + ", i64" * count + ")"
        assert ir.count(declaration) == 1, declaration
        args = "".join(f", i64 %arg{i}" for i in range(count))
        adapter = f"""define {ty} @{symbol}(i64 %address{args}) alwaysinline {{
  %view = inttoptr i64 %address to ptr
  %error = alloca {{ i1, ptr, i64, i32, i1 }}
  store i1 false, ptr %error
  %r = call {ty} @{method}(ptr null, ptr %view{args}{extra}, ptr %error)
  ret {ty} %r
}}"""
        ir = ir.replace(declaration, adapter)
    return ir


def bind_owners(ir):
    for name, signature, operation in (("naxus_string_dup", "pp", "duplicate"),
                                        ("naxus_string_free", "vp", "release")):
        result = "ptr" if signature[0] == "p" else "void"
        declaration = f"declare {result} @{name}(ptr)"
        assert ir.count(declaration) == 1
        # Implicit parameter copies use the ordinary heap (null context).
        body = bridge(name, signature, operation, 1, owner="StringStorage")
        call = f"@StringStorage.{operation}$.u64(ptr null, "
        assert body.count(call) == 1
        body = body.replace(call, f"@StringStorage.{operation}$.u64.u64(ptr null, i64 0, ")
        ir = ir.replace(declaration, body.replace(") {", ") alwaysinline {", 1))
    return ir


def build(sdk, work, *, tracked=True):
    packages = work / "packages"
    source = packages / "@naxus/text"
    shutil.copytree(ROOT / "standard/text/storage", source)
    shutil.copy2(ROOT / "standard/text/naxus.toml", source)
    for module in ("text-ffi", "string-positions", "string-scalar"):
        shutil.copy2(ROOT / f"standard/text/{module}.nx", source)
    shutil.copy2(MEMORY / "memory-ffi.nx", source)
    entry = work / "main.nx"
    calls = []
    wrappers = []
    for name, (signature, method) in EXPORTS.items():
        count = len(signature) - 1
        calls.append(f"this.storage.{method}({', '.join(['u64(0)'] * count)});")
        wrappers.append(bridge(name, signature, method, count, owner="StringStorage"))
    wrappers.append(bridge("text_borrowed_cut", "ppww", "cut", 3, owner="BorrowedSlice")
                    .replace("cut$.u64.u64.u64", "cut$.u64.i64.i64"))
    entry.write_text("import { StringStorage } from '@naxus/text/string-storage';\n"
                     "import { OwnedSlice } from '@naxus/text/owned-slice';\n"
                     "import { BorrowedSlice } from '@naxus/text/borrowed-slice';\n"
                     "class App { constructor(private storage: StringStorage, private slices: OwnedSlice,"
                     " private borrowed: BorrowedSlice) {} run() {\n"
                     'this.slices.cut("日", 0, 1);\n'
                     'this.borrowed.cut(u64(0), 0, 1);\n'
                     + "\n".join(calls) + "\nreturn 0.0; } }\n")
    checked = work / "checked.ll"
    subprocess.run([sdk / "bin/naxus-compiler", "compile", entry, packages, checked], cwd=work, check=True)
    ir = checked.read_text()
    methods = re.findall(r"define internal \w+ @((?:BorrowedSlice|OwnedSlice|StringStorage|StringScalar|StringPositions)\.[^(]+)\((.*?)(?=define |$)", ir, re.S)
    allowed = {"nx_load_word", "nx_store_word", "nx_store_byte", "nx_alloc_bytes",
               "nx_release_bytes", "nx_copy_bytes", "nx_zero_bytes", "nx_equal_bytes",
               "nx_load_byte", "nx_text_byte", "nx_text_size", "nx_text_word", "llvm.trap"}
    graph = {}
    for name, body in methods:
        calls = re.findall(r"call [^ ]+ @([^ (]+)\(", body)
        assert body.count("call ") == len(calls) and "invoke " not in body
        if name.startswith("BorrowedSlice."):
            assert set(READERS) <= set(calls) and "naxus_string_dup" not in calls
            graph[name] = {READERS[c][0] if c in READERS else c for c in calls} - allowed
        elif name.startswith("OwnedSlice."):
            assert calls.count("naxus_string_dup") == 1
            assert calls.index("naxus_string_dup") < calls.index("StringStorage.create$.u64.u64")
            assert "naxus_string_free" in calls
            graph[name] = (set(calls) - allowed - {"nx.text.replace", "naxus_string_dup", "naxus_string_free"}
                           | {"StringStorage.duplicate$.u64.u64", "StringStorage.release$.u64.u64"})
        else:
            graph[name] = set(calls) - allowed
    assert {name.split("$")[0] for name in graph} == {
        "StringStorage.data", "StringStorage.length", "StringStorage.create", "StringStorage.copy",
        "StringStorage.duplicate", "StringStorage.join", "StringStorage.take", "StringStorage.release",
        "StringStorage.open", "StringStorage.close", "StringStorage.payload", "StringStorage.shared",
        "StringStorage.largeSlot", "StringStorage.retain", "StringStorage.decrement",
        "StringStorage.bin", "StringStorage.reserve", "StringStorage.shortCopy", "StringStorage.retire",
        "StringStorage.bins", "StringStorage.small", "StringStorage.metadata",
        "OwnedSlice.cut", "BorrowedSlice.cut", "StringPositions.advance", "StringPositions.sliceSize",
        "StringPositions.seek", "StringScalar.read",
    }, graph
    while graph:
        leaves = {name for name, calls in graph.items() if not calls}
        assert leaves, graph
        graph = {name: calls - leaves for name, calls in graph.items() if name not in leaves}
    raw = work / "raw.ll"
    module = work / "module.ll"
    linked = work / "linked.bc"
    result = work / "text.ll"
    sysroot = subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
    profile = ["-include", ROOT / "scripts/track-alloc.h"] if tracked else []
    subprocess.run(["clang", "-isysroot", sysroot, "-I", sdk / "runtime", *profile,
                    "-O0", "-mcpu=generic", "-Xclang", "-disable-O0-optnone", "-emit-llvm", "-S",
                    MEMORY / "raw-memory.c", "-o", raw], check=True)
    target = [line for line in raw.read_text().splitlines() if line.startswith("target ")]
    assert len(target) == 2 and "target datalayout" not in ir and "target triple" not in ir
    module.write_text("\n".join([*target, bind_readers(bind_owners(ir)), *wrappers, SLICE]))
    subprocess.run(["llvm-link", raw, module, "-o", linked], check=True)
    public = set(EXPORTS) | {"text_cut", "text_borrowed_cut"}
    subprocess.run(["opt", *lowering(public), "-S", linked, "-o", result], check=True)
    code = result.read_text()
    assert "@main(" not in code and "@naxus_" not in code and "@nx_view_" not in code
    assert set(re.findall(r"^define [^@]*@(text_\w+)\(", code, re.M)) == public
    assert not re.search(r"call [^ ]+ @text_", code)
    if tracked:
        code = re.sub(r"^(define [^\n]*?) \{$", r"\1 sanitize_address {", code, flags=re.M)
        assert "sanitize_address" in code
        result.write_text(code)
    else:
        assert "tracked_" not in code and "sanitize_address" not in code
    return result


def check(sdk, work):
    unit = build(sdk, work)
    for opt in ("-O0", "-O2"):
        exe = work / ("ownership" + opt)
        subprocess.run([CC, opt, "-Wno-override-module", "-fsanitize=address,undefined",
                        "-fno-sanitize-recover=all", "-DNX_ALLOC_PROFILE", "-include", "scripts/track-alloc.h",
                        "scripts/track-alloc.c", "scripts/bootstrap/text-storage.c", unit, "-o", exe],
                       cwd=ROOT, check=True)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        bounds = subprocess.run([exe, "bounds"], cwd=work, capture_output=True, text=True, env=env, timeout=15)
        assert bounds.returncode == 0 and bounds.stderr.endswith("remaining=0 live=0\n"), bounds
        for args, count in (([], 4), (["scratch"], 19), (["slice"], 2), (["borrowed"], 1)):
            for at in range(count + 1):
                trial = {**env, "NX_FAIL_AT": str(at)} if at else env
                p = subprocess.run([exe, *args], cwd=work, capture_output=True, text=True, env=trial, timeout=15)
                assert p.returncode == int(at > 0) and not p.stdout, p
                assert p.stderr.endswith("remaining=0 live=0\n"), p
                assert f"allocations={at - 1 if at else count} " in p.stderr, p
                if not at:
                    print(opt, "isolated text storage", *args, p.stderr.strip())
            print(opt, count, "allocation failures unwound")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    with TemporaryDirectory() as tmp:
        check(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
