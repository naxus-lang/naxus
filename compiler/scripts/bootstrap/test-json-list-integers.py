"""Native constant and runtime list decoders against the shared decimal oracle."""
import os
from pathlib import Path
import re
import runpy
import sys
from tempfile import TemporaryDirectory

from instrument import instrument

STRICT = runpy.run_path(str(Path(__file__).with_name("test-strict-record.py")))
BASE = STRICT["BASE"]
ROOT = BASE["ROOT"]
run = BASE["run"]
CASES = STRICT["INTEGERS"]
PROFILES = (("debug", "-O0"), ("release", "-O2"))
INPUTS = ['[{"name":"𠮷","n":' + row["token"] + '}]' for row in CASES]
PROCESS = """import { Process } from '@naxus/process/process';
import { Item } from './item.nx';
class App {
  constructor(private process: Process) {}
  run() {
"""
RUNTIME = """
    let args = this.process.args();
    for (let i = 0; i < args.length(); i = i + 1) {
      let rows = Json.decode<List<Item>>(args[i]);
      if (Json.peekDecodeOk()) {
        console.log(i64(rows[0].n));
      } else { console.log("invalid"); }
    }
    return 0.0;
  }
}
"""


def build(work, sdk, profile, name):
    out = work / (profile + "-" + name)
    run(work, sdk / "bin/naxus-compiler", "build", work / "main.nx", sdk, out,
        *(["--release"] if profile == "release" else []))
    return out / "naxus", (out / "main.ll").read_text()


def check_numbers(work, sdk, kind, column):
    method = "readSigned"
    flag = "true" if kind == "i64" else "false"
    (work / "item.nx").write_text("struct Item { name: string; n: " + kind + "; }")
    direct = []
    expected = []
    for i, (raw, row) in enumerate(zip(INPUTS, CASES)):
        direct.append(f"""    let r{i} = Json.decode<List<Item>>('{raw}');
    if (Json.peekDecodeOk()) {{ console.log(i64(r{i}[0].n)); }} else {{ console.log("invalid"); }}""")
        value = row[column]
        expected.append("invalid" if value in ("syntax", "fraction", "range") else value)
    (work / "main.nx").write_text(PROCESS + "\n".join(direct) + RUNTIME)
    run(work, sdk / "bin/naxus", "check")
    for profile, _ in PROFILES:
        exe, ir = build(work, sdk, profile, kind)
        lines = run(work, exe, *INPUTS).stdout.splitlines()
        assert len(lines) == 2 * len(CASES), (profile, kind, lines)
        decoders = re.findall(r"define internal ptr @decode\.\d+\(ptr %text\) \{(.*?)ret ptr null \}", ir, re.S)
        assert len(decoders) == len(CASES) + 1, (kind, profile, len(decoders))
        assert ir.count("define internal %row.JsonIntegerResult @JsonInteger." + method + "$") == 1
        for i, (row, want) in enumerate(zip(CASES, expected)):
            for offset, path in ((0, "literal"), (len(CASES), "runtime")):
                got = lines[offset + i]
                assert got == want, (kind, profile, path, row["token"], want, got)
        # Every valid literal here fits the bounded optimization. All refusals
        # and the single argv decoder must go through the checked SDK method.
        for i, body in enumerate(decoders):
            dynamic = i == len(CASES) or expected[i] == "invalid"
            assert ("call ptr @naxus_json_parse_value" in body) == dynamic, (profile, kind, i)
            assert ("call ptr @naxus_json_number_token" in body) == dynamic
            assert ("call %row.JsonIntegerResult @JsonInteger." + method + "$" in body) == dynamic
            if dynamic:
                assert f", i1 {flag}, ptr %result, ptr %failed)" in body
            assert "fptosi" not in body and "as_number" not in body
        print(profile, kind, len(CASES), "literal + argv OK,", len(CASES) - expected.count("invalid"), "folded")


def tracked_program(work, sdk, ir, opt):
    tracked = work / "tracked.ll"
    tracked.write_text(ir)
    instrument(tracked)
    program = work / "tracked"
    run(ROOT, *BASE["CLANG"], "-Wno-override-module", opt, "-fsanitize=address", "-DNX_ALLOC_PROFILE",
        "-include", "scripts/track-alloc.h", "scripts/track-alloc.c", tracked,
        *(sdk / "runtime" / f"naxus_{unit}.c" for unit in ("json", "rt", "list", "map", "process")),
        "-lm", "-o", program)
    env = os.environ.copy()
    env.pop("NX_FAIL_AT", None)
    return program, env


def check_rows(work, sdk):
    (work / "item.nx").write_text("struct Item { name: string; n: i64; small: i32; price: double; }")
    good = '{"name":"𠮷","n":9007199254740993,"small":-2.147483648e9,"price":1.25}'
    inputs = []
    for bad in ('1.25', '1e-400', '1.00000000000000001', '9223372036854775808',
                '-9223372036854775809', '"1"', 'null', '1e+'):
        inputs.append(good.replace("9007199254740993", bad))
    inputs.append(good.replace("-2.147483648e9", "2147483648"))
    inputs.append(good.replace("-2.147483648e9", "-2147483649"))
    inputs.append(good.replace('"𠮷"', "123"))
    valid = "[" + ",".join([good] * 3) + "]"
    args = []
    for middle in inputs:
        args.extend(("[" + ",".join((good, middle, good)) + "]", valid))
    expected = ["invalid", "3", "𠮷", "9007199254740993", "-2147483648", "1.25"] * len(inputs)
    (work / "main.nx").write_text(PROCESS + RUNTIME.replace("console.log(i64(rows[0].n));", """console.log(rows.length());
        console.log(rows[0].name);
        console.log(rows[1].n);
        console.log(i64(rows[1].small));
        console.log(rows[2].price);"""))
    for profile, opt in PROFILES:
        exe, ir = build(work, sdk, profile, "mixed")
        assert run(work, exe, *args).stdout.splitlines() == expected
        assert ir.count("call double @naxus_json_value_as_number") == 1
        assert ir.count("call ptr @naxus_json_number_token") == 2
        assert "call void @naxus_list_ptr_free(ptr %list, ptr @drop.Item)" in ir
        program, env = tracked_program(work, sdk, ir, opt)
        result = run(work, program, *args, env=env)
        assert result.stdout.splitlines() == expected and result.stderr.endswith("remaining=0 live=0\n"), result
        print(profile, len(inputs), "whole-list refusals followed by valid rows,", result.stderr.strip())


def check_allocations(work, sdk):
    # Subtract startup, argv and printing using two otherwise identical runs.
    # Preserve the exact decoder’s pre-migration cost on arm64 (#153).
    (work / "item.nx").write_text("struct Item { name: string; n: int; }")
    totals = {1: [], 3: []}
    for count in (1, 101):
        (work / "main.nx").write_text(PROCESS + """
    let args = this.process.args();
    let total = 0;
    for (let i = 0; i < COUNT; i = i + 1) {
      let rows = Json.decode<List<Item>>(args[0]);
      if (Json.peekDecodeOk() == false) { return 1.0; }
      total = total + rows[0].n;
    }
    console.log(total);
    return 0.0;
  }
}
""".replace("COUNT", str(count)))
        _, ir = build(work, sdk, "release", "alloc-" + str(count))
        program, env = tracked_program(work, sdk, ir, "-O2")
        for size, samples in totals.items():
            raw = "[" + ",".join(['{"name":"a","n":123}'] * size) + "]"
            result = run(work, program, raw, env=env)
            assert result.stdout.strip() == str(count * 123), result
            match = re.fullmatch(r"allocations=(\d+) bytes=(\d+) peak=\d+ remaining=0 live=0\n", result.stderr)
            assert match, result
            samples.append(tuple(map(int, match.groups())))
    for size, calls, amount in ((1, 10, 343), (3, 24, 837)):
        once, repeated = totals[size]
        delta = [b - a for a, b in zip(once, repeated)]
        assert 0 < delta[0] <= calls * 100 and 0 < delta[1] <= amount * 100, (size, delta)
        print("release", size, "rows per decode,", delta[0] / 100, "allocations,", delta[1] / 100, "bytes")


def check_defaults(work, sdk):
    (work / "item.nx").write_text(
        'struct Item { name: string = "初=期"; n: i64 = -9007199254740993; weight: double = 2.5; small: i32 = -2147483648; }')
    (work / "main.nx").write_text(PROCESS + """
    let args = this.process.args();
    let rows = Json.decode<List<Item>>(args[0]);
    if (Json.peekDecodeOk() == false) { console.log("invalid"); return 0.0; }
    console.log(rows[0].name, rows[0].n, rows[0].weight, rows[0].small);
    return 0.0;
  }
}
""")
    for profile, _ in PROFILES:
        exe, _ = build(work, sdk, profile, "defaults")
        for row, output in (
                ('{}', ['初=期', '-9007199254740993', '2.5', '-2147483648']),
                ('{"weight":0,"n":0,"name":""}', ['', '0', '0', '-2147483648']),
                ('{"small":2147483647}', ['初=期', '-9007199254740993', '2.5', '2147483647']),
                ('{"small":2147483648}', ['invalid']),
                ('{"name":null}', ['invalid']), ('{"n":null}', ['invalid']),
                ('{"n":"1"}', ['invalid']), ('{"weight":null}', ['invalid']),
                ('{"n":9223372036854775808}', ['invalid']), ('{"unknown":0}', ['invalid'])):
            got = run(work, exe, "[" + row + "]").stdout.splitlines()
            assert got == output, (profile, row, got)
    print("Native missing fields, explicit values, nulls and exact integers OK")


def check_binding(work, sdk):
    # A reordered literal and one beyond the optimization limit still preserve
    # exact values. Explicit and implicit use must not introduce two readers.
    (work / "item.nx").write_text("struct Item { name: string; n: i64; }")
    entry = work / "main.nx"
    source = """import { Item } from "./item.nx";
import { JsonInteger } from '@naxus/json';
class App {
  constructor(private reader: JsonInteger) {}
  run() {
    let direct = this.reader.readI64("7", 0, 1);
    console.log(direct.value);
    let a = Json.decode<List<Item>>('[{"n":9007199254740993,"name":"日"}]');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    console.log(a[0].n);
    let b = Json.decode<List<Item>>('[{"name":"LONG","n":-9223372036854775808}]');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    console.log(b[0].n);
    return 0.0;
  }
}
""".replace("LONG", "x" * 2049)
    (work / "json-integer.nx").write_text("class JsonInteger { local(): int { return 8; } }")
    (work / "json-integer-result.nx").write_text("struct JsonIntegerResult { name: string; }")
    local = ('import { JsonIntegerResult } from "./json-integer-result.nx";\n' +
             source.replace("@naxus/json", "./json-integer.nx")
             .replace('readI64("7", 0, 1)', "local()").replace("direct.value", "direct"))
    for name, code, first in (("shared", source, "7"), ("scoped", local, "8")):
        entry.write_text(code)
        for profile, _ in PROFILES:
            exe, ir = build(work, sdk, profile, name)
            assert ir.count("call ptr @naxus_json_number_token") == 2
            # Both decoders use the same SDK reader. Native reachability keeps
            # the public wrapper only for the explicit SDK call, not its namesake.
            prefix = "" if name == "shared" else "nxpkg_"
            receiver = f"%row.{prefix}JsonIntegerResult @{prefix}JsonInteger."
            signed = receiver + "readSigned$"
            wrapper = [receiver + "readI64$"] if name == "shared" else []
            for op, expected in (("define internal", [signed] + wrapper),
                                 ("call", [signed] * (2 + len(wrapper)) + wrapper)):
                actual = re.findall(op + r" (%row\.\w+ @\w+\.read(?:Signed|I64|I32)\$)", ir)
                assert sorted(actual) == sorted(expected), (name, profile, op, actual)
            assert run(work, exe).stdout.splitlines() == [first, "9007199254740993", "-9223372036854775808"]
    print("fallback, shared SDK method and same-named local declarations OK")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    with TemporaryDirectory() as tmp:
        sdk = Path(sys.argv[1]).resolve()
        work = Path(tmp).resolve()
        BASE["project"](work, "native")
        for kind, column in (("int", "int_after_i32"), ("i64", "i64"), ("i32", "int_after_i32")):
            check_numbers(work, sdk, kind, column)
        check_rows(work, sdk)
        check_allocations(work, sdk)
        check_defaults(work, sdk)
        check_binding(work, sdk)
