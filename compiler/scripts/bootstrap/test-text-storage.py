"""Compile the private LP64 text storage with only the shared byte primitives."""
import argparse
from pathlib import Path
import os
import re
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory

from list_member import CC, ROOT, SOURCE as MEMORY, bridge, lowering
from text_member import EQUAL, VIEWS
from llvm_object import ir_object, native_ir
from search_member import INDEX, POSITIONS, SUFFIX, runtime_flags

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

READERS = {
    "nx_view_count": ("StringPositions.length$.string", "i64", 0, ""),
    "nx_view_index": ("StringPositions.resume$.string.i64.i64.i64.boolean", "i64", 3, ", i1 true"),
    "nx_view_offset": ("StringPositions.resume$.string.i64.i64.i64.boolean", "i64", 3, ", i1 false"),
    "nx_view_measure": ("StringPositions.slicePlan$.string.i64.i64", "i64", 2, ""),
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


def bind_word(ir):
    declaration = "declare i32 @nx_word_clz(i64)"
    assert ir.count(declaration) == 1
    return ir.replace(declaration, """declare i64 @llvm.ctlz.i64(i64, i1 immarg)
define i32 @nx_word_clz(i64 %word) alwaysinline {
  %count = call i64 @llvm.ctlz.i64(i64 %word, i1 false)
  %result = trunc i64 %count to i32
  ret i32 %result
}""")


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
                     'this.positions.length("A"); this.state.count(u64(0), u64(0));\n'
                     'this.state.index(u64(0), u64(0), u64(0), 0);\n'
                     'this.state.offset(u64(0), u64(0), u64(0), 0);\n'
                     'this.state.point(u64(0), u64(0), u64(0), 0);\n'
                     + "\n".join(calls) + "\nreturn 0.0; } }\n")
    checked = work / "checked.ll"
    subprocess.run([sdk / "bin/naxus-compiler", "compile", entry, packages, checked], cwd=work, check=True)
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
            graph[name] = {READERS[c][0] if c in READERS else c for c in calls} - allowed
        elif name.startswith("BorrowedSlice.cut"):
            assert calls.count("StringStorage.asciiPrefix$.u64.u64") == 1
            assert calls.count("BorrowedSlice.mixed$.u64.u64.i64.i64.u64") == 2
            graph[name] = set(calls) - allowed
        elif name.startswith("BorrowedSlice.mixed"):
            assert {"nx_view_seek", "nx_view_measure", "nx_view_scalar"} == set(READERS).intersection(calls) and "naxus_string_dup" not in calls
            # Only seek to the beginning. Measuring the range determines
            # whether a byte copy is safe, even for a literal U+FFFD.
            assert calls.count("nx_view_seek") == calls.count("nx_view_measure") == 1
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
        "StringStorage.bin", "StringStorage.reserve", "StringStorage.shortCopy", "StringStorage.retire",
        "StringStorage.bins", "StringStorage.small", "StringStorage.metadata", "StringStorage.ascii",
        "OwnedSlice.cut", "BorrowedSlice.cut", "BorrowedSlice.mixed", "StringPositions.advance", "StringPositions.sliceSize",
        "StringCursor.count", "StringCursor.offset", "StringCursor.index", "StringCursor.point", "StringCursor.find",
        "StringPositions.resume", "StringPositions.length",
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
                    MEMORY / "raw-memory.c", "-o", raw], check=True)
    target = [line for line in raw.read_text().splitlines() if line.startswith("target ")]
    assert len(target) == 2 and "target datalayout" not in ir and "target triple" not in ir
    module.write_text("\n".join([*target, bind_word(bind_readers(bind_owners(ir))), *wrappers, SLICE]))
    subprocess.run(["llvm-link", raw, module, "-o", linked], check=True)
    public = set(EXPORTS) | set(CURSORS) | {"text_cut", "text_borrowed_cut"}
    subprocess.run(["opt", *lowering(public), "-S", linked, "-o", result], check=True)
    code = result.read_text()
    assert "@main(" not in code and "@nx_view_" not in code
    # Only these two public ABI definitions are permitted. No declarations
    # or calls into the runtime may survive, including calls to these names.
    assert sorted(re.findall(r"@naxus_\w+", code)) == ["@naxus_string_bytes", "@naxus_string_eq"]
    assert "@nx_word_clz(" not in code and re.search(r"\bcall [^@\n]*@llvm\.ctlz\.i64\(", code)
    assert set(re.findall(r"^define [^@]*@((?:text_|naxus_)\w+)\(", code, re.M)) == public
    assert not re.search(r"call [^ ]+ @text_", code)
    if tracked:
        code = re.sub(r"^(define [^\n]*?) \{$", r"\1 sanitize_address {", code, flags=re.M)
        assert "sanitize_address" in code
        result.write_text(code)
    else:
        assert "tracked_" not in code and "sanitize_address" not in code
    return result


def checked_search(sdk, work, opt):
    """Compare the installed readers to a separately named runtime reference."""
    from prefix import run

    flags = [CC, opt, "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
             "-DNX_ALLOC_PROFILE", "-include", ROOT / "scripts/track-alloc.h"]
    # Rename only the definitions in the baseline. Do not let a preprocessor
    # alias redirect both calls in the client to the same implementation.
    run(work, *flags, "-Dnaxus_string_ends_with=reference_ends_with",
        "-Dnaxus_string_index_of=reference_index_of", "-Dnaxus_string_eq=reference_equal", "-c",
        sdk / "runtime/naxus_rt.c", "-o", "reference.o")
    run(work, *flags, "-c", ROOT / "scripts/bootstrap/text-search.c", "-o", "client.o")
    imports = run(work, "nm", "-uj", "client.o").splitlines()
    assert {"_reference_ends_with", "_reference_index_of", "_reference_equal",
            "_" + SUFFIX, "_" + INDEX, "_" + EQUAL} <= set(imports)
    run(work, *flags, ROOT / "scripts/track-alloc.c", ROOT / "scripts/bootstrap/text-readers.c",
        "client.o", "reference.o", SUFFIX + ".o", INDEX + ".o", EQUAL + ".o", "-o", "search-check")
    output = run(work, work / "search-check")
    assert output == "allocations=0 bytes=0 peak=0 remaining=0 live=0\n", output


def checked_views(sdk, work, *, development=False, packaged=False, reference=False):
    """Verify archive selection, empty programs and operation-specific callers."""
    from prefix import DYNAMIC, LOOP, MODES, run
    from prefix_member import ABI, installed

    def symbols(obj, flags="-gUj"):
        return run(work, "nm", flags, obj).splitlines()

    calls = {
        "bytes": ("args[0].byteLength() == 7", "naxus_string_bytes"),
        "suffix": ("args[0].endsWith(args[1])", "naxus_string_ends_with"),
        "index": ("args[0].indexOf(args[1]) == 1", "naxus_string_index_of"),
        "contains": ("args[0].contains(args[1])", "naxus_string_index_of"),
        "same": ("args[0] == args[1]", "naxus_string_eq"),
        "different": ("args[0] != args[1]", "naxus_string_eq"),
    }
    dead = {
        "unused": "",
        "unused-bytes": "size(s: string): int { return s.byteLength(); }",
        "unused-length": "size(s: string): int { return s.length(); }",
        "unused-point": "point(s: string): int { return s.codePointAt(1); }",
        "unused-char": "takeChar(s: string): string { return s.charAt(1); }",
        "unused-offset": "pos(s: string): int { return s.byteOffset(1); }",
        "unused-scalar": "pos(s: string): int { return s.scalarIndex(1); }",
        "unused-cut": "cut(s: string): string { return s.substring(0, 1); }",
        "unused-suffix": 'suffix(s: string): boolean { return s.endsWith("x"); }',
        "unused-index": 'find(s: string): int { return s.indexOf("x"); }',
        "unused-contains": 'has(s: string): boolean { return s.contains("x"); }',
        "unused-same": "same(s: string, t: string): boolean { if (s == t) { return true; } return false; }",
        "unused-different": "diff(s: string, t: string): boolean { if (s != t) { return true; } return false; }"
    }
    compiler = sdk / "bin/naxus-compiler"
    selected_names = set() if packaged else {"naxus_string_bytes"}
    if packaged:
        assert not installed(sdk)
    if development:
        assert installed(sdk)
        selected_names.add(ABI)
    if reference:
        assert development and not packaged
    search = development and not reference
    if search:
        selected_names.update((SUFFIX, INDEX, EQUAL))
    for mode, opt, flags in MODES:
        suffix = "_debug" if mode == "debug" else ""
        archive = sdk / "lib" / f"libnaxus_core{suffix}.a"
        table = run(work, "/usr/bin/ar", "t", archive).splitlines()
        if packaged:
            assert all(name + ".o" not in table for name in (*VIEWS, SUFFIX, INDEX))
        elif not any(name + ".o" in table for name in selected_names):
            assert not development
            continue
        assert table.count("rt_native.o") == 1
        assert all(table.count(name + ".o") == 1 for name in selected_names)
        run(work, "/usr/bin/ar", "x", archive, "rt_native.o", *(name + ".o" for name in selected_names))
        if packaged:
            for name in (*VIEWS, SUFFIX, INDEX):
                assert symbols("rt_native.o").count("_" + name) == 1
                assert symbols(archive).count("_" + name) == 1
        for name in selected_names:
            assert "_" + name not in symbols("rt_native.o")
            assert symbols(archive).count("_" + name) == 1
            assert symbols(name + ".o") == ["_" + name]
            imports = symbols(name + ".o", "-uj")
            if name == EQUAL:
                assert imports in (["_memcmp"], ["_bcmp"]), imports
            else:
                assert not imports
        if search:
            assert "text_equal.o" not in table
            checked_search(sdk, work, opt)
            if mode == "debug":
                assert table.count("text_positions.o") == 1
                run(work, "/usr/bin/ar", "x", archive, "text_positions.o")
                for name in POSITIONS:
                    assert "_" + name not in symbols("rt_native.o")
                    assert symbols(archive).count("_" + name) == 1
                assert all("_" + name in symbols("text_positions.o") for name in POSITIONS)
                assert "_nx_text_scratch" in symbols("rt_native.o")
                assert "_nx_text_scratch" in symbols("text_positions.o", "-uj")
                assert symbols(archive).count("_nx_text_scratch") == 1
        else:
            for name in (SUFFIX, INDEX):
                assert name + ".o" not in table
                assert symbols("rt_native.o").count("_" + name) == 1
                assert symbols(archive).count("_" + name) == 1

        def client(label, source, *selected):
            main = work / "main.nx"
            main.write_text(source)
            dest = work / (mode + "-" + label)
            run(work, compiler, "build", main, sdk, dest, *flags)
            exe = dest / "naxus"
            ir = (dest / "main.ll").read_text()
            names = symbols(exe)
            assert "_" + ABI not in names
            if not selected:
                assert "@naxus_string_" not in ir, label
                assert not any(s.startswith("_naxus_string_") for s in names), label
            for name in (*VIEWS, SUFFIX, INDEX):
                assert ("@" + name + "(" in ir) == (name in selected), (label, name)
                if name in selected_names or name in selected or not selected:
                    assert names.count("_" + name) == int(name in selected), (label, name)
            if search and mode == "debug":
                assert not any("_" + name in names for name in POSITIONS)
                assert names.count("_naxus_string_eq") == int("naxus_string_eq" in selected)
            return exe

        empty_size = None
        for label, method in dead.items():
            exe = client(label, "class App { " + method + " run() { return 0.0; } }")
            assert not run(work, exe)
            if not method:
                empty_size = exe.stat().st_size
            assert exe.stat().st_size == empty_size, label
        for label, (expression, symbol) in calls.items():
            exe = client(label, DYNAMIC.replace("args[0].startsWith(args[1])", expression), symbol)
            for a, b in (("", ""), ("日𐐀", "日𐐀"), ("日𐐀", "日𐐁"), ("é", "é"),
                         ("𐐀日", "日"), ("𐐀日x", "日")):
                expected = {"bytes": len(a.encode()) == 7, "same": a == b, "different": a != b,
                            "suffix": a.endswith(b), "index": a.find(b) == 1, "contains": b in a}
                assert not run(work, exe, a, b, status=int(not expected[label]))
        # A suffix match need not be the first occurrence. Both archive
        # members must link once even when contains also calls indexOf.
        combined = """import { Process } from '@naxus/process/process';
class App {
  constructor(private process: Process) {}
  run() {
    let args = this.process.args();
    let text = args[0];
    let key = args[1];
    let first = text.indexOf(key);
    let found = text.contains(key);
    if (found) {
      if (first < 0) { return 10.0; }
    } else {
      if (first != -1) { return 11.0; }
    }
    console.log(first);
    if (text.endsWith(key)) { return 0.0; }
    return 1.0;
  }
}"""
        exe = client("combined", combined, SUFFIX, INDEX)
        for a, b, first, status in (("", "", 0, 0), ("𐐀日x日", "日", 1, 0),
                                    ("𐐀日x", "日", 1, 1), ("é", "é", -1, 1)):
            assert run(work, exe, a, b, status=status) == f"{first}\n"
        if search:
            # Pull the cursor member back in. Slice a borrowed argument, then
            # compare, search and release the returned string in the caller.
            mixed = combined.replace("    let first =", """    console.log(text.length());
    console.log(text.byteOffset(1));
    console.log(text.scalarIndex(4));
    console.log(text.codePointAt(1));
    console.log(text.charAt(1));
    let part = text.substring(1, 3);
    if (part != "日A") { return 12.0; }
    let first =""")
            main = work / "main.nx"
            main.write_text(mixed)
            dest = work / (mode + "-positions")
            run(work, compiler, "build", main, sdk, dest, *flags)
            names = symbols(dest / "naxus")
            for name in (*POSITIONS, "naxus_string_eq", SUFFIX, INDEX):
                assert names.count("_" + name) == 1, name
            assert run(work, dest / "naxus", "𐐀日A日", "日") == "4\n4\n1\n26085\n日\n1\n"
        for method, key, symbol in (("endsWith", "本", "naxus_string_ends_with"),
                                    ("contains", "𐐀", "naxus_string_index_of")):
            loop = LOOP.replace('startsWith("日𐐀")', f'{method}("{key}")')
            assert run(work, client("loop-" + method, loop, symbol)) == "7\n"
        label = "packaged" if packaged else "C search reference" if reference else "development"
        print(mode, label, "text members,", len(dead), "unused,", len(calls), "dynamic, combined and two loop callers passed")


def reference_sdk(sdk, work):
    """Recheck callers with equality, suffix and index restored to C."""
    baseline = shutil.copytree(sdk, work / "sdk")
    for suffix, opt in (("_debug", "-O0"), ("", "-O2")):
        archive = baseline / "lib" / f"libnaxus_core{suffix}.a"
        table = subprocess.check_output(["/usr/bin/ar", "t", archive], text=True).splitlines()
        remove = [SUFFIX + ".o", INDEX + ".o", EQUAL + ".o"]
        if suffix:
            remove.append("text_positions.o")
        assert all(table.count(name) == 1 for name in remove)
        subprocess.run(["/usr/bin/ar", "d", archive, *remove], check=True)
        flags = ["-DNX_SPLIT_DECIMAL"] if "decimal.o" in table else []
        runtime = work / "rt_native.o"
        subprocess.run([CC, opt, "-DNX_STANDARD_BYTES", *flags, "-c",
                        baseline / "runtime/naxus_rt_native.c", "-o", runtime], check=True)
        subprocess.run(["/usr/bin/ar", "rcs", archive, runtime], check=True)
    return baseline


def check(sdk, work, *, development=False, from_package=False):
    if from_package:
        # CI starts with the exact distribution candidate. Check that
        # archive first, then build checked members only in a private copy.
        package = work / "packaged"
        package.mkdir()
        checked_views(sdk, package, packaged=True)
        sdk = shutil.copytree(sdk, work / "development")
        tools = runpy.run_path(str(Path(__file__).with_name("test-sdk.py")))
        tools["build_archives"](sdk, sdk / "bin/naxus-compiler")
        tools["checksums"](sdk)
    from prefix_member import installed
    checked_views(sdk, work, development=development or from_package or installed(sdk))
    if development or from_package:
        probe = work / "reference"
        probe.mkdir()
        baseline = reference_sdk(sdk, probe)
        checked_views(baseline, probe, development=True, reference=True)
    unit = native_ir(build(sdk, work))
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
        for args, count in ((["positions"], 0), ([], 4), (["scratch"], 19), (["slice"], 2), (["borrowed"], 1)):
            for at in range(count + 1):
                trial = {**env, "NX_FAIL_AT": str(at)} if at else env
                p = subprocess.run([exe, *args], cwd=work, capture_output=True, text=True, env=trial, timeout=15)
                assert p.returncode == int(at > 0) and not p.stdout, p
                assert p.stderr.endswith("remaining=0 live=0\n"), p
                assert f"allocations={at - 1 if at else count} " in p.stderr, p
                if not at:
                    print(opt, "isolated text storage", *args, p.stderr.strip())
            print(opt, count, "allocation failures unwound")
        # Repeat the public lifetime contract with the Naxus storage unit
        # backing the runtime's ordinary entries and thread-local context.
        runtime = work / ("thread" + opt)
        subprocess.run([CC, opt, "-Wno-override-module", "-fsanitize=address,undefined",
                        "-fno-sanitize-recover=all", "-DNX_ALLOC_PROFILE", "-DNX_SPLIT_TEXT",
                        "-include", "scripts/track-alloc.h", "scripts/track-alloc.c",
                        "scripts/bootstrap/text-lifetime.c", ROOT / "runtime/naxus_rt.c", unit, "-o", runtime],
                       cwd=ROOT, check=True)
        for at in (0, 1):
            trial = {**env, "NX_FAIL_AT": "1"} if at else env
            p = subprocess.run([runtime], cwd=work, env=trial, capture_output=True, text=True, timeout=15)
            assert p.returncode == 0 and not p.stdout and p.stderr.endswith("remaining=0 live=0\n"), p
            if at:
                assert "allocations=0 bytes=0 peak=0" in p.stderr
            else:
                print(opt, "thread-local Naxus storage", p.stderr.strip())


def storage_sdk(sdk, work):
    """Replace only the runtime member in a fresh copy of the development SDK."""
    trial = work / "trial"
    shutil.copytree(sdk, trial)
    unit = build(sdk, work, tracked=False)
    # Remove the test-only slice entries and their readers before linking.
    public = set(EXPORTS) - {"text_take"}
    slim = work / "storage.ll"
    subprocess.run(["opt", "-passes=internalize,globaldce,verify",
                    "-internalize-public-api-list=" + ",".join(sorted(public)),
                    "-S", unit, "-o", slim], check=True)
    assert set(re.findall(r"^define [^@]*@((?:text_|naxus_)\w+)\(", slim.read_text(), re.M)) == public
    for suffix, opt in (("_debug", "-O0"), ("", "-O2")):
        archive = trial / "lib" / f"libnaxus_core{suffix}.a"
        table = subprocess.check_output(["/usr/bin/ar", "t", archive], text=True).splitlines()
        assert table.count("rt_native.o") == 1 and "text-storage.o" not in table
        # The trial supplies both view definitions with the checked storage
        # unit, even if the input is an older self-contained C archive.
        # The replacement runtime also provides cursor operations.
        for member in (*(symbol + ".o" for symbol in VIEWS), "text_positions.o", "text_equal.o"):
            if member in table:
                assert table.count(member) == 1
                subprocess.run(["/usr/bin/ar", "d", archive, member], check=True)
        flags = ["-DNX_SPLIT_DECIMAL"] if "decimal.o" in table else []
        if SUFFIX + ".o" in table:
            assert INDEX + ".o" in table
            flags.extend(runtime_flags(work, trial / "runtime/naxus_rt_native.c"))
        runtime = work / "rt_native.o"
        storage = work / "text-storage.o"
        subprocess.run([CC, opt, "-DNX_SPLIT_TEXT", *flags, "-c", trial / "runtime/naxus_rt_native.c",
                        "-o", runtime], check=True)
        ir_object(slim, storage, opt)
        subprocess.run(["/usr/bin/ar", "rcs", archive, runtime, storage], check=True)
        symbols = subprocess.check_output(["nm", "-g", archive], text=True)
        for name in (*public, "naxus_string_dup", "naxus_string_free", "naxus_string_concat", SUFFIX, INDEX):
            assert symbols.count(" T _" + name + "\n") == 1, name
        assert "_text_borrowed_cut" not in symbols and "_text_cut\n" not in symbols
    return trial


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--development", action="store_true")
    mode.add_argument("--from-package", action="store_true")
    mode.add_argument("--self-build", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        sdk, work = args.sdk.resolve(), Path(tmp).resolve()
        if args.self_build:
            from prefix import generations
            generations(sdk, storage_sdk(sdk, work), work, "Naxus text storage",
                        ("text_create", "text_duplicate", "text_join", "text_release", "text_ascii"))
        else:
            check(sdk, work, development=args.development, from_package=args.from_package)
