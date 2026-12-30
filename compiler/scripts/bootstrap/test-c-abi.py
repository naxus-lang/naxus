"""Exercise the self-hosted synchronous C ABI independently of libpq."""
from pathlib import Path
import os
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "scripts/bootstrap/fixtures/c-abi"
CC = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
TYPES = (FIX / "probe-ffi.nx").read_text()
NAMES = ", ".join(re.findall(r"function (probe_\w+)", TYPES))
IMPORT = f"import {{ {NAMES}, strlen }} from './probe-ffi.nx';\n"
ONE = 'let a = probe_new(CInt(1)); '
TWO = ONE + 'let b = probe_optional(CInt(2)); if (b == null) { return 8.0; } '
BYTES = 'let data = probe_bytes(a, CInt(1)); '
NAME = 'let name = probe_name(a); '
LOG = 'open 1\nopen 2\n'
DROP = 'drop 2\ndrop 1\n'


def run(*cmd, status=0, **kwargs):
    result = subprocess.run(cmd, text=True, timeout=30, capture_output=True, cwd=ROOT, **kwargs)
    assert result.returncode == status, (cmd, result.returncode, result.stdout[:300], result.stderr[:400])
    return result


def check(work, sdk):
    driver = sdk / "bin/naxus-compiler"
    entry = work / "main.nx"
    ffi = work / "probe-ffi.nx"
    ffi.write_text(TYPES)
    (work / "syntax-error.nx").write_text("struct SyntaxError { phase: string; offset: int; }")
    source = IMPORT + 'import { SyntaxError } from "./syntax-error.nx";\n'

    def compile_case(name, body, helpers="", reject=False):
        entry.write_text(source + f"class App {{ {helpers} run() {{ {body} return 0.0; }} }}")
        ir = work / (name + ".ll")
        result = run(driver, "compile", entry, sdk / "packages", ir, status=int(reject))
        if reject:
            assert not ir.exists() and (result.stderr + result.stdout).strip(), name
        return ir

    def execute(name, body, expected, error="", helpers="", inject=False):
        ir = compile_case(name, body, helpers)
        instrument(ir)
        binary = work / name
        for opt in ("-O0", "-O2"):
            run(*CC, "-Wno-override-module", opt, "-fsanitize=address", "-DNX_ALLOC_PROFILE",
                "-include", "scripts/track-alloc.h", "scripts/track-alloc.c", ir, FIX / "probe.c",
                "runtime/naxus_rt.c", "runtime/naxus_list.c", "-o", binary)
            env = os.environ.copy()
            env.pop("NX_FAIL_AT", None)
            p = run(binary, status=int(bool(error)), env=env)
            assert p.stdout == expected and error in p.stderr, (name, p)
            assert p.stderr.endswith("remaining=0 live=0\n"), p
            if inject:
                count = int(re.search(r"allocations=(\d+)", p.stderr)[1])
                assert count > 0
                for i in range(1, count + 1):
                    env["NX_FAIL_AT"] = str(i)
                    fail = run(binary, status=1, env=env)
                    assert fail.stdout == LOG + DROP and "OutOfMemoryError" in fail.stderr, (i, fail)
                    assert fail.stderr.endswith("remaining=0 live=0\n"), (i, fail)
                print(opt, count, "allocation failures unwound in reverse order")
        print(name, "OK")

    execute("values", TWO + NAME + '''
      if (name == null) { return 1.0; }
      console.log(cCopy(name));
      let data = probe_bytes(a, CInt(1));
      unsafe {
        console.log(int(cByteAt(data, 3)));
        let value = cCopyBytes(data, 3);
        console.log(i64(probe_data(value, 3)));
        console.log(cCopyOwned(b));
      }
      let bytes = [u8(65), u8(0), u8(66)];
      console.log(i64(probe_data(bytes.slice(0, 3), 3)));
      console.log(int(probe_ptr(null, null)));
      let numbers = new Array<i64, 2> {};
      numbers[0] = 42;
      unsafe { console.log(int(probe_ptr(addressOf(&mut numbers), null))); }
      console.log(int(probe_null(null, null)));
      console.log(int(CInt(2147483647)));
      console.log(int(CInt(-2147483648)));
      console.log(i64(CUInt(u32(4294967295))));
      console.log(i64(CSize(u64(4294967296))));
      let count = 4;
      console.log(int(probe_send(cStrings(this.arg("雪"), null, "", this.arg("二")), CUInt(count), CInt(9))));
      console.log(int(probe_send(null, CUInt(0), CInt(9))));
    ''', LOG + "A\n255\n4294967295\nB\n4294967295\n1\n1\n1\n2147483647\n-2147483648\n4294967295\n4294967296\n雪\n二\n1\n1\n" + DROP,
            helpers="arg(text: string): string { console.log(text); return text; }")
    execute("floating", """
      let value = probe_double(1.25, CInt(4), 0.0 - 0.5);
      if (probe_double(value, CInt(-2), 0.25) != 0.0 - 8.75) { return 1.0; }
    """, "")
    execute("widths", """
      let high: u64 = 0xffffffffffffffff;
      let low: i32 = -2147483648;
      console.log(probe_wide(-9223372036854775808, high, CInt(low)));
      console.log(probe_wide(9223372036854775807, high, CInt(low)));
      console.log(probe_wide(i64(low), high, CInt(low)));
      let count: int = 50000;
      console.log(probe_wide(i64(count * count), high, CInt(low)));
      console.log(probe_wide(i64(count) * i64(count), high, CInt(low)));
    """, "-9223372036854775808\n9223372036854775807\n-2147483648\n-1794967296\n2500000000\n")
    execute("typed", '''
      let texts = new List<string> {};
      texts.add("日本");
      let size: CSize = strlen(texts[0]);
      console.log(int(size));
      let p: Ptr<u32> = probe_oid();
      if (p == null) { return 1.0; }
      let oid: CUInt = probe_number(p);
      console.log(int(oid));
      let bytes = [u8(33), u8(65)];
      unsafe {
        let first: CInt = probe_byte(addressOf(&mut bytes));
        console.log(int(first));
      }
    ''', "6\n25\n33\n")
    execute("owned", TWO + BYTES + '''
      unsafe {
        let x = cCopyBytes(data, 1);
        let y = cCopyOwned(b);
        let s = x + y;
        if (int(probe_len(s)) != 2) { return 2.0; }
        if (int(probe_send(cStrings("雪", null, "", "二" + ""), CUInt(4), CInt(9))) != 1) { return 3.0; }
      }
    ''', LOG + DROP, inject=True)
    execute("loop", "for (let i = 0; i < 3; i = i + 1) { " + TWO + " }", (LOG + DROP) * 3)
    execute("partial", ONE + "let b = probe_optional(CInt(0)); if (b == null) { return 0.0; }",
            "open 1\ndrop 1\n")
    execute("throw", TWO + 'if (a != null) { throw new SyntaxError { phase: "parse", offset: 1 }; }',
            LOG + DROP, "unhandled error")
    execute("method", "console.log(this.bad());", LOG + DROP, "CIntegerRangeError",
            helpers="bad(): int { " + TWO.replace("8.0", "8") + "return int(CUInt(0 - 1)); }")
    failures = {
        "InvalidHandleError": ["let c = probe_new(CInt(0));", "let c = probe_bytes(a, CInt(0));"],
        "AllocationSizeError": ['let x = probe_send(cStrings("x"), CUInt(2), CInt(9));',
                                "let x = probe_send(null, CUInt(2), CInt(9));"],
        "CIntegerRangeError": ["let n = CInt(i64(2147483648));", "let n = CInt(i64(-2147483649));",
                               "let n = CUInt(i64(4294967296));", "let n = CSize(0 - 1);"],
        "InvalidCStringError": ['let x = cCopy(probe_bad(a));', BYTES + 'unsafe { let x = cCopyBytes(data, 4); }',
                                BYTES + 'unsafe { let x = probe_len(cCopyBytes(data, 3)); }',
                                BYTES + 'unsafe { let x = probe_send(cStrings(cCopyBytes(data, 3)), CUInt(1), CInt(9)); }'],
    }
    for error, cases in failures.items():
        for i, case in enumerate(cases):
            execute(error + str(i), TWO + case, LOG + DROP, error)

    invalid = [
        "let n: int = 3; let bad = probe_double(n, CInt(1), 1.0);",
        "let n = probe_mix(a, probe_bytes(a, CInt(1)));",
        "let n: int = 1; let bad = probe_wide(n, u64(0), CInt(0));",
        "let bad: Ptr<int> = probe_oid();", "let bad: CInt = CUInt(2);",
        "let n = CUInt(2.0);", "let n = CInt(true);", "let n = CSize(1.0);",
        "let n = probe_len(null);", "let n = probe_ptr(1, null);", 'let n = probe_data("x", CInt(1));',
        'let n = probe_send(cStrings(), CUInt(0), CInt(9));', 'let n = cStrings("x");',
        'let n = probe_send(cStrings(1), CUInt(1), CInt(9));', "probe_drop(a);", "let n = a;",
        "let n = cCopyOwned(a);", BYTES + "let n = cByteAt(data, 0);", BYTES + "let n = cCopyBytes(data, 1);",
        BYTES + "let n = cCopy(data);", NAME + "let n = cCopy(name);", NAME + "name = probe_name(a);",
        NAME + "if (name == null) { console.log(1); } let n = cCopy(name);",
        NAME + "if (a != null) { if (name == null) { return 0.0; } } let n = cCopy(name);",
        BYTES + NAME + "unsafe { let n = cCopyBytes(data, 1); }",
        BYTES + "unsafe { let n = cCopyBytes(data, int(probe_len(probe_bad(a)))); }",
        "unsafe { let n = cCopyBytes(probe_bytes(a, CInt(1)), int(probe_len(probe_bad(a)))); }",
        "if (probe_new(CInt(1)) == null) { return 1.0; }",
        "let h = probe_optional(CInt(0)); let n = probe_name(h);",
    ]
    for i, body in enumerate(invalid):
        compile_case(f"invalid{i}", ONE + body, reject=True)
    malformed = [('BorrowedFrom("h")', 'BorrowedFrom("n")'), ('@BorrowedFrom("h")', ''),
                 ('CountedBy("args", "count")', 'CountedBy("args", "missing")'),
                 ('CountedBy("args", "count")', 'CountedBy("count", "flags")')]
    for i, (old, new) in enumerate(malformed):
        ffi.write_text(TYPES.replace(old, new))
        compile_case(f"declaration{i}", ONE, reject=True)
    print(len(invalid) + len(malformed), "invalid programs rejected before IR")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        check(Path(tmp).resolve(), Path(sys.argv[1]).resolve())
