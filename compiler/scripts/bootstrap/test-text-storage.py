"""Compile the private LP64 text storage with only the shared byte primitives."""
import argparse
from pathlib import Path
import os
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory

from list_member import CC, ROOT
from text_member import EQUAL, VIEWS
from text_readers import bind_words
from count_member import LENGTH
from llvm_object import native_ir
from search_member import INDEX, POSITIONS, SUFFIX
from text_storage import OWNERS, SCAN, build


def checked_search(sdk, work, opt):
    """Compare the installed readers to a separately named runtime reference."""
    from prefix import run

    flags = [CC, opt, "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
             "-DNX_ALLOC_PROFILE", "-include", ROOT / "scripts/track-alloc.h"]
    # Rename only the definitions in the baseline. Do not let a preprocessor
    # alias redirect both calls in the client to the same implementation.
    run(work, *flags, "-Dnaxus_string_ends_with=reference_ends_with",
        "-Dnaxus_string_index_of=reference_index_of", "-Dnaxus_string_eq=reference_equal",
        "-Dnaxus_string_length=reference_length", "-c",
        sdk / "runtime/naxus_rt.c", "-o", "reference.o")
    run(work, *flags, "-c", ROOT / "scripts/bootstrap/text-search.c", "-o", "client.o")
    imports = run(work, "nm", "-uj", "client.o").splitlines()
    assert {"_reference_ends_with", "_reference_index_of", "_reference_equal",
            "_reference_length", "_" + LENGTH, "_" + SUFFIX, "_" + INDEX, "_" + EQUAL} <= set(imports)
    run(work, *flags, ROOT / "scripts/track-alloc.c", ROOT / "scripts/bootstrap/text-readers.c",
        "client.o", "reference.o", SUFFIX + ".o", INDEX + ".o", EQUAL + ".o", LENGTH + ".o",
        "-o", "search-check")
    output = run(work, work / "search-check")
    assert output == "allocations=0 bytes=0 peak=0 remaining=0 live=0\n", output


def checked_views(sdk, work, *, development=False, packaged=False, reference=False):
    """Verify archive selection, empty programs and operation-specific callers."""
    from prefix import DYNAMIC, LOOP, MODES, run
    from prefix_member import ABI, installed

    def symbols(obj, flags="-gUj"):
        return run(work, "nm", flags, obj).splitlines()

    calls = {
        "length": ("args[0].length() == 2", LENGTH),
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
        selected_names.update((SUFFIX, INDEX, EQUAL, LENGTH))
    for mode, opt, flags in MODES:
        suffix = "_debug" if mode == "debug" else ""
        archive = sdk / "lib" / f"libnaxus_core{suffix}.a"
        table = run(work, "/usr/bin/ar", "t", archive).splitlines()
        if packaged:
            assert all(name + ".o" not in table for name in (*VIEWS, SUFFIX, INDEX, LENGTH))
        elif not any(name + ".o" in table for name in selected_names):
            assert not development
            continue
        assert table.count("rt_native.o") == 1
        assert all(table.count(name + ".o") == 1 for name in selected_names)
        run(work, "/usr/bin/ar", "x", archive, "rt_native.o", *(name + ".o" for name in selected_names))
        if packaged:
            for name in (*VIEWS, SUFFIX, INDEX, LENGTH):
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
            if "NX_STANDARD_CURSOR" in (sdk / "runtime/naxus_rt.c").read_text():
                for unit, names in (("text-storage.o", OWNERS), ("text-scan.o", SCAN)):
                    assert table.count(unit) == 1
                    run(work, "/usr/bin/ar", "x", archive, unit)
                    exports = set(symbols(unit))
                    assert {"_" + symbol for symbol in names} <= exports
                    assert not any(name.startswith("_StringStorage.ascii") for name in exports)
                assert "_seek_boundary" not in run(work, "nm", "rt_native.o")
                assert "_text_ascii" not in symbols(archive)
                assert "_text_range" not in symbols("text-storage.o")
                assert "_text_release" not in symbols("text-scan.o")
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
            for name in (SUFFIX, INDEX, LENGTH):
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
            for name in (*VIEWS, SUFFIX, INDEX, LENGTH):
                assert ("@" + name + "(" in ir) == (name in selected), (label, name)
                if name in selected_names or name in selected or not selected:
                    assert names.count("_" + name) == int(name in selected), (label, name)
            if search and mode == "debug":
                assert not any("_" + name in names for name in (*POSITIONS, *SCAN))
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
                expected = {"length": len(a) == 2, "bytes": len(a.encode()) == 7, "same": a == b, "different": a != b,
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
            for name in (*POSITIONS, LENGTH, "naxus_string_eq", SUFFIX, INDEX):
                assert names.count("_" + name) == 1, name
            assert run(work, dest / "naxus", "𐐀日A日", "日") == "4\n4\n1\n26085\n日\n1\n"
        for method, key, symbol in (("endsWith", "本", "naxus_string_ends_with"),
                                    ("contains", "𐐀", "naxus_string_index_of")):
            loop = LOOP.replace('startsWith("日𐐀")', f'{method}("{key}")')
            assert run(work, client("loop-" + method, loop, symbol)) == "7\n"
        label = "packaged" if packaged else "C search reference" if reference else "development"
        print(mode, label, "text members,", len(dead), "unused,", len(calls), "dynamic, combined and two loop callers passed")


def reference_sdk(sdk, work):
    """Recheck callers with equality, length, suffix and index restored to C."""
    baseline = shutil.copytree(sdk, work / "sdk")
    for suffix, opt in (("_debug", "-O0"), ("", "-O2")):
        archive = baseline / "lib" / f"libnaxus_core{suffix}.a"
        table = subprocess.check_output(["/usr/bin/ar", "t", archive], text=True).splitlines()
        remove = [SUFFIX + ".o", INDEX + ".o", EQUAL + ".o", LENGTH + ".o"]
        if "text-storage.o" in table:
            remove.extend(("text-storage.o", "text-scan.o"))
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


def check_word_order():
    declarations = "declare i32 @nx_word_first_bit(i64)\ndeclare i32 @nx_word_clz(i64)"
    for order, op in (("e", "cttz"), ("E", "ctlz")):
        ir = bind_words(declarations, [f'target datalayout = "{order}-i64:64"'], storage=True)
        first, leading = ir.split("define i32 @nx_word_clz")
        assert f"call i64 @llvm.{op}.i64(i64 %word, i1 false)" in first
        assert "call i64 @llvm.ctlz.i64(i64 %word, i1 false)" in leading
        assert ir.count("declare i64 @llvm.ctlz.i64") == 1
        assert ir.count("declare i64 @llvm.cttz.i64") == int(order == "e")


def check(sdk, work, *, development=False, from_package=False):
    check_word_order()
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
        # Keep the original reader as an independent cursor oracle.
        for label, flags in (("storage", []), ("storage-cursor", ["-DNX_STANDARD_CURSOR"])):
            runtime = work / (label + opt)
            subprocess.run([CC, opt, "-Wno-override-module", "-fsanitize=address,undefined",
                            "-fno-sanitize-recover=all", "-DNX_ALLOC_PROFILE", "-DNX_SPLIT_TEXT", *flags,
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
                    print(opt, label, p.stderr.strip())


def storage_sdk(sdk, work):
    """Test the same members and native compiler flags as the development build."""
    trial = work / "trial"
    shutil.copytree(sdk, trial)
    tools = runpy.run_path(str(Path(__file__).with_name("test-sdk.py")))
    tools["build_archives"](trial, sdk / "bin/naxus-compiler")
    tools["checksums"](trial)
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
            # Release discards the standalone create adapter: both character
            # extraction and the empty slice call StringStorage directly.
            # Check every archive entry above and only live compiler imports here.
            generations(sdk, storage_sdk(sdk, work), work, "Naxus text storage",
                        ("text_duplicate", "text_join", "text_release",
                         "text_offset", "text_index", "text_range"))
        else:
            check(sdk, work, development=args.development, from_package=args.from_package)
