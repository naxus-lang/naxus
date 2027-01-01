"""Build the checked UTF-8 ownership and cursor members for the development SDK."""
from pathlib import Path
import re
import shutil
import subprocess

from list_member import ROOT, bridge, storage_lowering
from text_member import VIEWS
from text_readers import READERS, bind_readers, bind_words

EXPORTS = {
    **VIEWS,
    "text_open": ("p", "open"),
    "text_close": ("vp", "close"),
    "text_create": ("ppw", "create"),
    "text_ascii": ("wppw", "ascii"),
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

CURSORS = {
    "text_count": ("wpp", "count"),
    "text_offset": ("wpppw", "offset"),
    "text_index": ("wpppw", "index"),
    "text_point": ("wpppw", "point"),
}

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


def build(sdk, work, *, tracked=True, compiler=None, standard=ROOT / "standard"):
    packages = work / "packages"
    source = packages / "@naxus/text"
    shutil.copytree(standard / "text/storage", source)
    shutil.copy2(standard / "text/naxus.toml", source)
    for module in ("text-ffi", "string-positions", "string-scalar"):
        shutil.copy2(standard / f"text/{module}.nx", source)
    shutil.copy2(standard / "list" / "memory-ffi.nx", source)
    entry = work / "main.nx"
    calls = []
    wrappers = []
    for name, (signature, method) in EXPORTS.items():
        count = len(signature) - 1
        owner, field = ("StringView", "view") if name in VIEWS else ("StringStorage", "storage")
        calls.append(f"this.{field}.{method}({', '.join(['u64(0)'] * count)});")
        wrappers.append(bridge(name, signature, method, count, owner=owner))
    for name, (signature, method) in CURSORS.items():
        count = len(signature) - 1
        adapter = bridge(name, signature, method, count, owner="StringCursor")
        if count == 4:
            adapter = adapter.replace(".u64.u64.u64.u64(", ".u64.u64.u64.i64(")
        wrappers.append(adapter)
    wrappers.append(bridge("text_borrowed_cut", "ppww", "cut", 3, owner="BorrowedSlice")
                    .replace("cut$.u64.u64.u64", "cut$.u64.i64.i64"))
    for name, method, indices in (("text_range", "range", 2), ("text_char", "character", 1)):
        signature = "pppp" + "w" * indices
        wrappers.append(bridge(name, signature, method, 3 + indices, owner="BorrowedSlice")
                        .replace(method + "$" + ".u64" * (3 + indices),
                                 method + "$.u64.u64.u64" + ".i64" * indices))
    entry.write_text("import { StringView } from '@naxus/text/string-view';\n"
                     "import { StringStorage } from '@naxus/text/string-storage';\n"
                     "import { OwnedSlice } from '@naxus/text/owned-slice';\n"
                     "import { BorrowedSlice } from '@naxus/text/borrowed-slice';\n"
                     "import { StringCursor } from '@naxus/text/string-cursor';\n"
                     "import { StringPositions } from '@naxus/text/string-positions';\n"
                     "class App { constructor(private positions: StringPositions, private state: StringCursor,"
                     " private storage: StringStorage, private slices: OwnedSlice,"
                     " private borrowed: BorrowedSlice, private view: StringView) {} run() {\n"
                     'this.slices.cut("日", 0, 1);\n'
                     'this.borrowed.cut(u64(0), 0, 1);\n'
                     'this.borrowed.range(u64(0), u64(0), u64(0), 0, 0);\n'
                     'this.borrowed.character(u64(0), u64(0), u64(0), 0);\n'
                     'this.positions.length("A"); this.state.count(u64(0), u64(0));\n'
                     'this.state.index(u64(0), u64(0), u64(0), 0);\n'
                     'this.state.offset(u64(0), u64(0), u64(0), 0);\n'
                     'this.state.point(u64(0), u64(0), u64(0), 0);\n'
                     + "\n".join(calls) + "\nreturn 0.0; } }\n")
    checked = work / "checked.ll"
    subprocess.run([compiler or sdk / "bin/naxus-compiler", "compile", entry, packages, checked], cwd=work, check=True)
    ir = checked.read_text()
    methods = re.findall(r"define internal \w+ @((?:StringCursor|BorrowedSlice|OwnedSlice|StringStorage|StringView|StringScalar|StringPositions)\.[^(]+)\((.*?)(?=define |$)", ir, re.S)
    allowed = {"nx_load_word", "nx_load_word_at", "nx_store_word", "nx_store_byte", "nx_alloc_bytes",
               "nx_release_bytes", "nx_copy_bytes", "nx_zero_bytes", "nx_equal_bytes",
               "nx_load_byte", "nx_text_byte", "nx_text_size", "nx_text_word", "nx_word_clz", "llvm.trap"}
    graph = {}
    for name, body in methods:
        calls = re.findall(r"call [^ ]+ @([^ (]+)\(", body)
        assert body.count("call ") == len(calls) and "invoke " not in body
        if name.startswith("StringCursor."):
            assert not {"naxus_string_dup", "nx_alloc_bytes", "nx_release_bytes"} & set(calls)
            if name.startswith("StringCursor.countUncached$"):
                assert {"StringCursor.asciiRun$.u64.u64", "nx_view_scalar", "nx_view_count"} <= set(calls)
            if name.startswith("StringCursor.asciiRun$"):
                assert "nx_word_first_bit" in calls
                calls = [c for c in calls if c != "nx_word_first_bit"]
            graph[name] = {READERS[c][0] if c in READERS else c for c in calls} - allowed
        elif name.startswith("BorrowedSlice.cut"):
            assert calls.count("StringStorage.asciiPrefix$.u64.u64") == 1
            assert calls.count("BorrowedSlice.mixed$.u64.u64.i64.i64.u64") == 2
            graph[name] = set(calls) - allowed
        elif name.startswith("BorrowedSlice.mixed"):
            assert calls.count("nx_view_seek") == 1
            assert calls.count("BorrowedSlice.copyRange$.u64.u64.u64.i64.i64.i64.i64") == 1
            graph[name] = {READERS[c][0] if c in READERS else c for c in calls} - allowed
        elif name.startswith("BorrowedSlice.copyRange"):
            assert {"nx_view_scalar"} == set(READERS).intersection(calls) and "naxus_string_dup" not in calls
            assert calls.count("StringCursor.asciiRun$.u64.u64") == 1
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
        "StringView.data", "StringView.length", "StringView.equal", "StringStorage.create", "StringStorage.copy",
        "StringStorage.duplicate", "StringStorage.join", "StringStorage.take", "StringStorage.release",
        "StringStorage.open", "StringStorage.close", "StringStorage.payload", "StringStorage.shared",
        "StringStorage.largeSlot", "StringStorage.retain", "StringStorage.decrement",
        "StringStorage.bin", "StringStorage.reserve", "StringStorage.shortCopy", "StringStorage.sameShort", "StringStorage.retire",
        "StringStorage.bins", "StringStorage.small", "StringStorage.metadata", "StringStorage.ascii",
        "OwnedSlice.cut", "BorrowedSlice.cut", "BorrowedSlice.mixed", "BorrowedSlice.copyRange", "BorrowedSlice.range", "BorrowedSlice.character", "StringPositions.advance", "StringPositions.sliceSize",
        "StringCursor.count", "StringCursor.countUncached", "StringCursor.asciiRun",
        "StringCursor.offset", "StringCursor.index",
        "StringCursor.point", "StringCursor.find",
        "StringPositions.resume", "StringPositions.length", "StringPositions.countTail",
        "StringPositions.seek", "StringPositions.asciiWidth", "StringPositions.slicePlan",
        "StringScalar.read", "StringScalar.decode",
        "StringStorage.asciiPrefix", "StringStorage.asciiBlocks", "StringStorage.asciiGroup",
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
                    standard / "list" / "raw-memory.c", "-o", raw], check=True)
    target = [line for line in raw.read_text().splitlines() if line.startswith("target ")]
    assert len(target) == 2 and "target datalayout" not in ir and "target triple" not in ir
    # Specialize position units and the slice entry at their callers.
    # Avoid passing a redundant exception frame to infallible duplication.
    for method in ("StringCursor.find", "BorrowedSlice.copyRange", "StringStorage.duplicate", "StringStorage.copy", "StringStorage.create"):
        pattern = r"(define internal i64 @" + re.escape(method) + r"\$[^\n]*?\)) \{"
        ir, matches = re.subn(pattern, r"\1 alwaysinline {", ir)
        assert matches == 1, method
    module.write_text("\n".join([*target, bind_words(bind_readers(bind_owners(ir)), target, storage=True),
                                 *wrappers, SLICE]))
    subprocess.run(["llvm-link", raw, module, "-o", linked], check=True)
    public = set(EXPORTS) | set(CURSORS) | {"text_cut", "text_borrowed_cut", "text_range", "text_char"}
    flags = storage_lowering(public)
    flags[0] = flags[0].replace("always-inline", "forceattrs,always-inline")
    for primitive in ("nx_zero", "nx_storage", "nx_valid_alignment", "nx_release"):
        flags.append(f"-force-attribute={primitive}:alwaysinline")
    subprocess.run(["opt", *flags, "-S", linked, "-o", result], check=True)
    code = result.read_text()
    assert "@main(" not in code and "@nx_view_" not in code
    # Only these two public ABI definitions are permitted. No declarations
    # or calls into the runtime may survive, including calls to these names.
    assert sorted(re.findall(r"@naxus_\w+", code)) == ["@naxus_string_bytes", "@naxus_string_eq"]
    assert "@nx_word_clz(" not in code and re.search(r"\bcall [^@\n]*@llvm\.ctlz\.i64\(", code)
    assert "@nx_word_first_bit(" not in code and re.search(r"\bcall [^@\n]*@llvm\.ct[lt]z\.i64\(", code)
    assert set(re.findall(r"^define [^@]*@((?:text_|naxus_)\w+)\(", code, re.M)) == public
    assert not re.search(r"call [^ ]+ @text_", code)
    if tracked:
        code = re.sub(r"^(define [^\n]*?) \{$", r"\1 sanitize_address {", code, flags=re.M)
        assert "sanitize_address" in code
        result.write_text(code)
    else:
        assert "tracked_" not in code and "sanitize_address" not in code
    return result


SCAN = {"text_offset", "text_index", "text_point", "text_range", "text_char"}
OWNERS = set(EXPORTS) - set(VIEWS) - {"text_take", "text_ascii"}


def members(sdk, work, compiler, standard):
    work.mkdir()
    unit = build(sdk, work, tracked=False, compiler=compiler, standard=standard)
    # Cursor.find now owns the ASCII cache lookup. Drop the former C
    # adapter and all test-only entry points before building the archive.
    public = OWNERS | SCAN
    slim = work / "storage.ll"
    subprocess.run(["opt", "-passes=internalize,globaldce,verify",
                    "-internalize-public-api-list=" + ",".join(sorted(public)),
                    "-S", unit, "-o", slim], check=True)
    assert set(re.findall(r"^define [^@]*@((?:text_|naxus_)\w+)\(", slim.read_text(), re.M)) == public
    # Keep position readers out of links that only need ownership. LLVM
    # extraction leaves one hidden definition of the shared arena reserve.
    positions = work / "text-scan.ll"
    owners = work / "text-storage.ll"
    select = ["--func=" + name for name in sorted(SCAN)]
    select.append(r"--rfunc=^(StringStorage[.]ascii|StringCursor[.]|StringScalar[.])")
    shared = {"StringStorage.reserve$.u64.u64"}
    for path, options in ((positions, []), (owners, ["--delete"])):
        subprocess.run(["llvm-extract", *select, *options, "-S", slim, "-o", path], check=True)
        keep = SCAN if path == positions else OWNERS | shared
        subprocess.run(["opt", "-passes=internalize,globaldce,verify",
                        "-internalize-public-api-list=" + ",".join(sorted(keep)),
                        "-S", path, "-o", path], check=True)
    # Code generation can outline helpers. Check the private references
    # after extraction as well as the exported C entry points.
    for path, dependencies in ((owners, set()), (positions, shared)):
        imports = set(re.findall(r'^declare [^@]*@"([^"]+)"', path.read_text(), re.M))
        assert imports <= dependencies, imports
    return {path.name: path for path in (owners, positions)}


def codegen_flags(level):
    # Use the length member's Debug register allocation for checked loops.
    return [] if level else ["-fno-experimental-isel", "-mllvm", "-optimize-regalloc=1"]
