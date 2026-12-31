"""Compare List storage at the Native ABI and through unmodified SDK clients."""
from pathlib import Path
import os
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from list_member import CC, READ, UNITS, ROOT, prepare, tracked_sources

MODES = (("debug", "-O0", ()), ("release", "-O2", ("--release",)))
ROWS = """read(x: int): int {
    let rows = new List<int> {};
    for (let i = 0; i < x; i = i + 1) { rows.add(i); }
    return rows[x - 1];
}"""
METHODS = {
    "dead-rows": ROWS,
    "dead-parameter": "read(rows: List<int>, i: int): int { return rows[i]; }",
    "dead-strings": """read(x: string): string {
        let rows = new List<string> {};
        rows.add(x);
        return rows[0];
    }""",
    "live-rows": ROWS,
}
CASES = {
    "widths": ("""
        let small = new List<int> {};
        let wide = new List<i64> {};
        for (let i = 0; i < 129; i = i + 1) {
          small.add(i);
          wide.add(i64(9007199254740993) + i64(i));
        }
        console.log(sizeOf<int>());
        console.log(sizeOf<i64>());
        console.log(small[128]);
        console.log(wide[128]);""", "4\n8\n128\n9007199254741121\n"),
    "borrow": ("""
        let words = new List<string> {};
        words.add("先頭");
        for (let i = 1; i < 65; i = i + 1) { words.add(words[0]); }
        console.log(words[64]);
        console.log(words.length());""", "先頭\n65\n"),
    "empty": ("", ""),
    "text": ('console.log("空".length());', "1\n"),
    "dead": ("if (false) { let xs = new List<int> {}; xs.add(42); }", ""),
    "dead-rows": ("", ""),
    "dead-parameter": ("", ""),
    "dead-strings": ("", ""),
    "live-rows": ("console.log(this.read(65));", "64\n"),
}


def run(cwd, *args, env=None):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=90, env=env)
    assert p.returncode == 0, (args, p.stdout[:300], p.stderr[:1600])
    return p


def read_unit(work, archive, mode):
    # Standalone C SDKs predate the split. Require the isolated member
    # explicitly for development builds, and audit it whenever present.
    names = run(work, "/usr/bin/ar", "t", archive).stdout.splitlines()
    if "list-read.o" not in names:
        assert "--development" not in sys.argv
        return
    assert names.count("list-read.o") == 1 and "list.o" not in names
    objects = [key + ".o" for key in UNITS]
    assert all(names.count(name) == 1 for name in objects)
    run(work, "/usr/bin/ar", "x", archive, *objects)
    defined = run(work, "nm", "-gUj", archive).stdout.splitlines()
    assert sorted(name[1:] for name in defined if name.startswith("_naxus_list_")) == sorted(UNITS.values())
    for key, symbol in UNITS.items():
        assert run(work, "nm", "-gUj", key + ".o").stdout.splitlines() == ["_" + symbol]
        imports = set(run(work, "nm", "-uj", key + ".o").stdout.splitlines())
        if key in ("list-replace", "list-pop", "list-take"):
            assert imports <= {"_malloc", "_aligned_alloc", "_free", "_memcpy", "_memmove"}
        elif key in ("list-append", "list-try-append", "list-int-push", "list-f64-push", "list-bool-push"):
            assert "_realloc" in imports and imports <= {"_realloc", "_memcpy", "_memmove"}
        elif key == "list-ptr-reserve":
            required = {"_malloc", "_aligned_alloc", "_free"}
            assert required <= imports <= required | {"_memcpy", "_memmove"}
        elif key.endswith("-reserve"):
            assert {"_malloc", "_free"} <= imports <= {"_malloc", "_free", "_memcpy", "_memmove"}
        elif key.endswith("-new"):
            assert imports == {"_calloc"}
        elif key.endswith("-in"):
            required = {"_calloc", "_malloc", "_free"}
            if key == "list-ptr-in":
                required.add("_aligned_alloc")
                # Clearing the larger row header in a region can use memset.
                assert required <= imports <= required | {"_memset", "_bzero"}
            else:
                assert imports == required
        elif key == "list-drop" or key.endswith("-free"):
            assert imports == {"_free"}
        elif key == "list-value-push":
            assert {"_aligned_alloc", "_free", "_malloc", "_realloc"} <= imports
            assert imports <= {"_aligned_alloc", "_free", "_malloc", "_realloc", "_memcpy", "_memmove"}
        elif key == "list-string-view":
            assert imports == {"_strlen"}
        elif key == "list-string-pop":
            assert imports == {"_strlen", "_free", "_naxus_string_dup"}
        elif key == "list-string-set":
            assert imports == {"_malloc", "_free", "_memchr", "_memcpy"}
        elif key in ("list-string-push", "list-string-push-cstr"):
            read = "_strlen" if key.endswith("-cstr") else "_memchr"
            required = {"_malloc", "_free", "_memcpy", "_realloc", read}
            assert required <= imports <= required | {"_memmove"}
        elif key == "list-string-remove":
            assert imports == {"_strlen", "_memcmp", "_free", "_memmove"}
        elif key.endswith("-remove"):
            assert imports == {"_memmove"}
        elif key == "list-string-clone":
            assert imports == {"_malloc", "_calloc", "_free", "_abort", "_memcpy", "_strlen"}
        elif key.endswith("-clone"):
            assert "_abort" in imports
            assert imports <= {"_malloc", "_aligned_alloc", "_calloc", "_free", "_abort",
                               "_memcpy", "_memmove"}
        else:
            assert not imports
    # With no dead stripping, referencing only the borrow must not pull
    # in List creation, destruction, string conversion or allocation.
    (work / "borrow.c").write_text(
        "extern void *naxus_list_ptr_get(void *, long long);\n"
        "int main(void) { return naxus_list_ptr_get(0, 0) != 0; }\n")
    binary = mode + "-borrow"
    run(work, CC, "borrow.c", archive, "-o", binary)
    run(work, work / binary)
    assert run(work, "nm", "-gUj", binary).stdout.splitlines().count("_" + READ) == 1
    assert run(work, "nm", binary).stdout.count("_naxus_") == 1

    # A single append, clone or destructor must also link independently
    # of the legacy List member, other entry points and string helpers.
    for key, signature in (("list-append", "int {}(void *, void *)"),
                           ("list-try-append", "int {}(void *, void *)"),
                           ("list-value-push", "int {}(void *, const void *, size_t, size_t)"),
                           ("list-drop", "void {}(void *, void (*)(void *))"),
                           ("list-clone", "void *{}(void *, void *(*)(void *))"),
                           ("list-int-clone", "void *{}(void *, void *(*)(void *))"),
                           ("list-bool-clone", "void *{}(void *, void *(*)(void *))"),
                           ("list-f64-clone", "void *{}(void *, void *(*)(void *))"),
                           ("list-ptr-reserve", "int {}(void *, size_t, size_t, size_t)"),
                           ("list-boxed-reserve", "int {}(void *, size_t)"),
                           ("list-string-view", "int {}(void *, long long, void *)"),
                           ("list-string-push", "int {}(void *, const void *)"),
                           ("list-string-set", "int {}(void *, long long, const void *)"),
                           ("list-int-remove", "int {}(void *, long long)"),
                           ("list-bool-remove", "int {}(void *, char)"),
                           ("list-f64-remove", "int {}(void *, double)"),
                           ("list-string-remove", "int {}(void *, const void *)"),
                           ("list-string-clone", "void *{}(void *, void *(*)(void *))")):
        symbol = UNITS[key]
        arity = {"list-value-push": 4, "list-string-view": 3, "list-string-set": 3}.get(key, 2)
        args = ", ".join(["0"] * arity)
        source = work / (key + ".c")
        body = f"{symbol}({args}); return 0;"
        if key in ("list-ptr-reserve", "list-boxed-reserve"):
            extra = ", 0, 0" if key == "list-ptr-reserve" else ""
            body = f"size_t p[7] = {{0}}; return {symbol}(p, 0{extra}) != 1;"
        source.write_text(f"#include <stddef.h>\nextern {signature.format(symbol)};\n"
                          f"int main(void) {{ {body} }}\n")
        binary = mode + "-" + key
        run(work, CC, source, archive, "-o", binary)
        run(work, work / binary)
        symbols = run(work, "nm", binary).stdout
        assert symbols.count("_naxus_") == 1 and " T _" + symbol + "\n" in symbols


def boundary(sdk, work, implementation):
    work.mkdir()
    runtime = sdk / "runtime"
    sources = tracked_sources(sdk, work, implementation)
    profiles = []
    for mode, opt, _ in MODES:
        exe = work / mode
        common = [CC, "-I", runtime, opt, "-Wno-override-module", "-fsanitize=address,undefined",
                  "-fno-sanitize-recover=all"]
        archive = sdk / "lib" / ("libnaxus_core" + ("_debug" if mode == "debug" else "") + ".a")
        read_unit(work, archive, mode)
        run(ROOT, *common, "scripts/bootstrap/list-failure.c", archive, "-o", exe)
        run(work, exe)
        if implementation == "Naxus":
            # Observe calls to tracked_free without changing the allocator or
            # interposing on libc. The reference C code permits free(NULL).
            tracker = work / "tracker.o"
            run(ROOT, *common, "-Dtracked_free=record_free", "-c", "scripts/track-alloc.c",
                "-o", tracker)
            run(ROOT, *common, "-DNX_CHECK_SCALAR_FREE", "scripts/bootstrap/list-failure.c",
                tracker, *sources, runtime / "naxus_rt.c", "-o", exe)
            assert run(work, exe).stderr.endswith("live=0\n")
        run(ROOT, *common, "scripts/bootstrap/list-abi.c", archive, "-o", exe)
        assert run(work, exe).stdout == "ok\n"
        # Exercise the linked archive before rebuilding with instrumentation.
        # Sanitizers can change the lowering of block copies.
        scan = run(work, exe, "scan")
        assert not scan.stdout and not scan.stderr, scan
        run(ROOT, *common, "-DNX_ALLOC_PROFILE", "-include", "scripts/track-alloc.h",
            "scripts/track-alloc.c", "scripts/bootstrap/list-abi.c", *sources,
            runtime / "naxus_rt.c", "-o", exe)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        # A refused allocation must neither invoke the row copier nor
        # leave the destination header live.
        for at in (1, 2):
            abort = subprocess.run([exe, "clone-failure"], cwd=work, capture_output=True,
                                   env={**env, "NX_FAIL_AT": str(at)}, timeout=10)
            assert abort.returncode == 70 and not abort.stderr, (at, abort)
        # Nine entries cross the first growth boundary. Both scalar
        # copies and their headers must be complete before publication.
        # Reject the following allocation too to prove the sweep is exact.
        cases = [(("scalar-failure", str(i)), 2) for i in range(3)]
        # Header, reserved table, then nine individual string copies.
        cases.extend([(("text-failure",), 11), (("binary-failure",), 11)])
        for args, count in cases:
            for at in range(1, count + 1):
                abort = subprocess.run([exe, *args], cwd=work, capture_output=True,
                                       env={**env, "NX_FAIL_AT": str(at)}, timeout=10)
                assert abort.returncode == 72 and not abort.stderr, (args, at, abort)
            success = run(work, exe, *args, env={**env, "NX_FAIL_AT": str(count + 1)})
            assert not success.stderr
        scan = run(work, exe, "scan", env=env)
        assert not scan.stdout and scan.stderr.endswith("remaining=0 live=0\n"), scan
        for args in ([], ["inject"]):
            p = run(work, exe, *args, env=env)
            assert p.stdout == ("" if args else "ok\n") and p.stderr.endswith("remaining=0 live=0\n"), p
            print(mode, implementation, args, p.stderr.strip(), flush=True)
        count = int(re.search(r"allocations=(\d+)", p.stderr)[1])
        assert count >= 32  # Includes growth, replacement and pop with embedded NUL.
        profiles.append(p.stderr)
        for at in range(1, count + 1):
            failed = run(work, exe, "inject", env={**env, "NX_FAIL_AT": str(at)})
            assert failed.stderr.endswith("remaining=0 live=0\n"), (at, failed)
            assert f"allocations={at-1} " in failed.stderr, (at, failed)
    return profiles


def clients(sdk, work):
    work.mkdir()
    entry = work / "main.nx"
    records = {}
    for mode, _, flags in MODES:
        for label, (body, expected) in CASES.items():
            entry.write_text("class App { " + METHODS.get(label, "") + " run() { " + body + " return 0.0; } }")
            out = work / (mode + "-" + label)
            run(work, sdk / "bin/naxus-compiler", "build", entry, sdk, out, *flags)
            ir = (out / "main.ll").read_bytes()
            exe = out / "naxus"
            assert run(work, exe).stdout == expected
            symbols = run(work, "nm", exe).stdout
            deps = run(work, "otool", "-L", exe).stdout.splitlines()[1:]
            if label == "widths":
                assert b"getelementptr (i32, ptr null, i32 1)" in ir
                assert b"getelementptr (i64, ptr null, i32 1)" in ir
                assert symbols.count(" T _naxus_list_value_push\n") == 1
            elif label == "borrow":
                assert symbols.count(" T _naxus_list_string_push\n") == 1
                assert symbols.count(" T _naxus_list_string_get\n") == 1
                assert b"@naxus_list_string_get_cstr" not in ir
            elif label == "live-rows":
                assert b"@App.read" in ir and b"@naxus_list_ptr_get(" in ir
                assert symbols.count(" T _naxus_list_ptr_get\n") == 1
            else:
                assert b"@App.read" not in ir
                assert b"@naxus_list_" not in ir and "naxus_list_" not in symbols
                records[mode, label, "unused"] = exe.read_bytes()
            records[mode, label] = ir, deps
    return records


def stages(sdk, work):
    for mode, _, flags in MODES:
        driver = sdk / "bin/naxus-compiler"
        products = []
        for stage in (2, 3):
            dest = work / f"{mode}-{stage}"
            subprocess.run([driver, "build", ROOT / "src/main.nx", sdk, dest, *flags],
                           cwd=ROOT.parent, check=True, timeout=600)
            driver = dest / "naxus"
            products.append(dest)
        for name in ("main.ll", "main.o", "naxus"):
            assert (products[0] / name).read_bytes() == (products[1] / name).read_bytes(), (mode, name)
        assert run(work, "nm", driver).stdout.count(" T _naxus_list_value_push\n") == 1
        print(mode, "List self-build passed", flush=True)


def test(sdk, work):
    trial = prepare(sdk, work)
    reference = boundary(sdk, work / "reference", "C")
    assert reference == boundary(sdk, work / "development", "development")
    assert reference == boundary(trial, work / "candidate", "Naxus")
    assert clients(sdk, work / "client-before") == clients(trial, work / "client-after")
    print("List layouts, lifetime, failure sweep, client IR and unused controls passed")
    if "--self-build" in sys.argv:
        stages(trial, work)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    with TemporaryDirectory() as folder:
        test(Path(sys.argv[1]).resolve(), Path(folder).resolve())
