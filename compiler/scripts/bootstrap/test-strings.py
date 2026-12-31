"""Scalar indexing, UTF-8 byte lengths and owned results through the public SDK."""
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument
from prefix import test as test_prefix
from text_readers import check as check_readers

ROOT = Path(__file__).resolve().parents[2]
PROFILES = (("debug", ()), ("release", ("--release",)))
# No normalization. The last two scalars in the mixed case are separate.
CASES = (
    ("", 0, ()),
    ("日", 3, ("日",)),
    ("𐐀", 4, ("𐐀",)),
    ("A日𐐀", 8, ("A", "日", "𐐀")),
    ("é", 2, ("é",)),
    ("é", 3, ("e", "́")),
    ("Aé日𐐀é", 13, ("A", "é", "日", "𐐀", "e", "́")),
)
RUNTIME = """class App {
  at(s: string, i: int): string { return s.charAt(i); }
  read(s: string): void {
    console.log(s.length());
    console.log(s.byteLength());
    for (let i = -1; i <= s.length() + 1; i = i + 1) {
      console.log(this.at(s, i));
    }
    console.log(s.charAt(2147483647));
    console.log(s.charAt(-2147483648));
    console.log(s.charAt(0));
  }
  run() {
"""
OWNERSHIP = """class App {
  select(s: string, i: int): string { return s.charAt(i); }
  replace(s: string): void {
    let first = s.charAt(0);
    let next = first;
    for (let i = 1; i <= s.length(); i = i + 1) {
      next = s.charAt(i);
      console.log(next.byteLength());
    }
    console.log(first);
    console.log(this.select(s, 1));
    let part = s.substring(1, s.length());
    let copy = part;
    part = s.substring(0, 0);
    console.log(copy);
    console.log(part.byteLength());
  }
  run() { this.replace("日𐐀"); return 0.0; }
}"""

COUNTED_BYTES = """import { StandardStreams } from '@naxus/io/standard-streams';
class App {
  constructor(private streams: StandardStreams) {}
  run() {
    let text = "AA" + this.streams.ascii(0);
    let copy = text;
    let joined = text + this.streams.ascii(66);
    text = "x";
    console.log(copy.byteLength());
    console.log(copy.length());
    console.log(copy.codePointAt(2));
    let trailing = copy.charAt(2);
    copy = "x";
    console.log(trailing.byteLength());
    let tail = joined.substring(2, 4);
    joined = "x";
    console.log(tail.byteLength());
    console.log(tail.codePointAt(0));
    console.log(tail.codePointAt(1));
    return 0.0;
  }
}"""

# Specify byte positions, scalar positions and slice results independently
# of either target's string primitives. Do not normalize composed input.
VIEWS = (
    ("", "", 0, 0, 0, -1, "", 0, True, True),
    ("A日𐐀", "", 2, 2, 4, -1, "", 0, True, True),
    ("A日𐐀", "日𐐀", 1, 3, 1, -1, "日𐐀", 1, False, True),
    ("日𐐀", "日𐐀", 0, 2, 0, -1, "日𐐀", 0, True, True),
    ("日𐐀", "日𐐁", 0, 2, 0, -1, "日𐐀", -1, False, False),
    ("𐐀A𐐀", "𐐀", 0, 1, 0, -1, "𐐀", 0, True, True),
    ("𐐀日A", "日", 1, 2, 4, -1, "日", 1, False, False),
    ("é", "é", 1, 2, 1, -1, "́", -1, False, False),
    ("é", "é", 1, 1, 2, -1, "", -1, False, False),
    ("�a", "�", 0, 2, 0, -1, "�a", 0, True, False),
    # Four failed candidates can have equal first and last words.
    # A later match after a supplementary scalar starts at byte 24, scalar 21.
    ("𐐀" + "a" * 28 + "baaaaaaaa", "aaaaaaaabaaaaaaaa", 21, 38, 24, 22, "aaaaaaaabaaaaaaaa", 21, False, True),
    ("a" * 28, "aaaaaaaabaaaaaaaa", 0, 17, 0, 1, "a" * 17, -1, False, False),
)


def view_checks(execute):
    # An argument crosses a method boundary. Reassign the owner after
    # taking a slice, then read both the returned value and its copy.
    body = """
    console.log(text.byteOffset(start));
    console.log(text.scalarIndex(text.byteOffset(start)));
    console.log(text.scalarIndex(between));
    console.log(text.indexOf(key));
    if (text.contains(key)) { console.log(1); } else { console.log(0); }
    if (text.startsWith(key)) { console.log(1); } else { console.log(0); }
    if (text.endsWith(key)) { console.log(1); } else { console.log(0); }
    let same = this.equal(text, key);
    let different = this.different(text, key);
    if (same == 1.0) { console.log(1); } else { console.log(0); }
    if (different == 1.0) { console.log(1); } else { console.log(0); }
    if (same + different != 1.0) { console.log("unexpected comparison result"); }
    let owner = text;
    let part = owner.substring(start, end);
    let copy = part;
    owner = "changed";
    part = owner;
    if (this.matches(copy, key)) { console.log(1); } else { console.log(0); }
    console.log(copy);
    return copy;
"""
    calls = []
    expected = []
    for text, key, start, end, offset, next_index, part, index, prefix, suffix in VIEWS:
        between = offset + 1
        calls.append(f'console.log(this.read("{text}", "{key}", {start}, {end}, {between}));')
        expected.extend([offset, start, next_index, index, int(index >= 0), int(prefix), int(suffix),
                         int(text == key), int(text != key), int(part == key), part, part])
    # String equality returns numeric predicates (ADR 0018). An ordinary
    # condition can use the result to return a boolean to its caller.
    source = """class App {
  equal(a: string, b: string): double { return a == b; }
  different(a: string, b: string): double { return a != b; }
  matches(a: string, b: string): boolean {
    if (a == b) { return true; }
    return false;
  }
  read(text: string, key: string, start: int, end: int, between: int): string {
""" + body + "} run() {\n" + "\n".join(calls) + "\nreturn 0.0; } }"
    execute(source, "".join(f"{line}\n" for line in expected))


def query_parameters(execute, cli, work, target):
    # Both arguments are live through each call. Mutating a parameter after
    # the query must still leave the caller's value alone.
    execute("""class App {
  first(a: string, b: string): int { return a.indexOf(b); }
  prefix(a: string, b: string): boolean { return a.startsWith(b); }
  suffix(a: string, b: string): boolean { return a.endsWith(b); }
  has(a: string, b: string): boolean { return a.contains(b); }
  size(a: string): int { return a.byteLength(); }
  count(a: string): int { return a.length(); }
  offset(a: string, n: int): int { return a.byteOffset(n); }
  position(a: string, n: int): int { return a.scalarIndex(n); }
  reposition(a: string, b: string): int {
    let before = a.byteOffset(2);
    a = b;
    return before + a.scalarIndex(3);
  }
  recount(a: string, b: string): int {
    let before = a.length();
    a = b;
    return before + a.length();
  }
  same(a: string, b: string): boolean { if (a == b) { return true; } return false; }
  different(a: string, b: string): boolean { if (a != b) { return true; } return false; }
  replace(a: string, b: string): boolean {
    if (a != b) { a = b; }
    if (a == b) { return true; }
    return false;
  }
  change(a: string, b: string): int {
    let first = a.indexOf(b);
    a = b;
    return first + a.byteLength();
  }
  run() {
    let s = "𐐀日A日";
    console.log(this.first(s, "日"));
    if (this.prefix(s, "𐐀")) { console.log(2); }
    if (this.suffix(s, "日")) { console.log(3); }
    if (this.has(s, "")) { console.log(4); }
    console.log(this.size(s));
    console.log(this.count(s));
    console.log(this.offset(s, 2));
    console.log(this.offset(s, 5));
    console.log(this.position(s, 7));
    console.log(this.position(s, 1));
    console.log(this.reposition(s, "日"));
    console.log(this.recount(s, "日"));
    if (this.same(s, "𐐀日A日")) { console.log(5); }
    if (this.different(s, "𐐀日A月")) { console.log(6); }
    if (this.same(s, "𐐀日A月")) { return 1.0; }
    if (this.different(s, s)) { return 2.0; }
    if (this.same(s, s)) { console.log(s); }
    if (this.replace(s, "日")) { console.log(7); }
    console.log(this.change(s, "日"));
    console.log(s);
    return 0.0;
  }
}""", "1\n2\n3\n4\n11\n4\n7\n-1\n2\n-1\n8\n5\n5\n6\n𐐀日A日\n7\n4\n𐐀日A日\n")
    if target == "native":
        path = work / "queries.ll"
        run(work, cli, "compile", "main.nx", "-o", path)
        ir = path.read_text()
        for method, symbol in (("first", "index_of"), ("prefix", "starts_with"),
                               ("suffix", "ends_with"), ("has", "index_of"),
                               ("size", "bytes"), ("change", "index_of"),
                               ("count", "length"), ("recount", "length"),
                               ("offset", "byte_offset"), ("position", "scalar_index"),
                               ("reposition", "byte_offset"), ("reposition", "scalar_index"),
                               ("same", "eq"), ("different", "eq"), ("replace", "eq")):
            body = ir.split(" @App." + method + "$", 1)[1].split("}", 1)[0]
            kind = "double" if symbol == "eq" else "i64"
            assert f"call {kind} @naxus_string_{symbol}(" in body, method
            for name in ("naxus_string_dup", "naxus_string_free", "nx.text.replace"):
                assert ("@" + name + "(" in body) == (method in ("change", "replace", "recount", "reposition")), (method, name)


def run(work, *args, status=0, env=None):
    p = subprocess.run(args, cwd=work, text=True, capture_output=True, env=env, timeout=45)
    assert p.returncode == status, p
    return p.stdout + p.stderr


def track(cli, work):
    ir = work / "owned.ll"
    run(work, cli, "compile", "main.nx", "-o", ir)
    assert "call ptr @naxus_string_char_at(" in ir.read_text()
    assert "call ptr @naxus_string_substring(" in ir.read_text()
    assert "call i64 @naxus_string_bytes(" in ir.read_text()
    instrument(ir)
    for level in ("-O0", "-O2"):
        binary = work / "tracked"
        run(ROOT, "xcrun", "clang", "-Wno-override-module", level, "-fsanitize=address",
            "-DNX_ALLOC_PROFILE", "-include", "scripts/track-alloc.h", "scripts/track-alloc.c",
            ir, "runtime/naxus_rt.c", "-o", binary)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        result = run(work, binary, env=env)
        assert result.endswith("remaining=0 live=0\n"), result
        count = int(re.search(r"allocations=(\d+)", result)[1])
        assert count >= 4
        for n in range(1, count + 1):
            env["NX_FAIL_AT"] = str(n)
            result = run(work, binary, status=1, env=env)
            assert "OutOfMemoryError" in result and result.endswith("remaining=0 live=0\n"), (n, result)
        print(level, count, "allocation failures unwound")


def verify(cli, work, target):
    work.mkdir()
    (work / "naxus.toml").write_text(f'name="probe"\nversion="1"\ntarget="{target}"\n')
    main = work / "main.nx"
    editor = (cli.with_name("naxus-editor"), "editor", main, "diagnostics", "0")
    outputs = set()

    def execute(source, expected):
        main.write_text(source)
        run(work, cli, "check")
        run(work, *editor)
        for profile, flags in PROFILES:
            run(work, cli, "build", *flags)
            out = work / "out" / profile
            command = [out / "probe"] if target == "native" else ["node", out / "main.mjs"]
            actual = run(work, *command)
            assert actual == expected, (target, profile, actual, expected)
            outputs.add(command[-1])

    literals = "class App { run() {\n"
    calls = RUNTIME
    lines = []
    for text, size, scalars in CASES:
        calls += f'this.read("{text}");\n'
        literals += f'console.log("{text}".length()); console.log("{text}".byteLength());\n'
        for i in (*range(-1, len(scalars) + 2), 2147483647, -2147483648, 0):
            literals += f'console.log("{text}".charAt({i}));\n'
        lines.extend([str(len(scalars)), str(size), "", *scalars, "", "", "", "",
                      scalars[0] if scalars else ""])
    expected = "\n".join(lines) + "\n"
    for source in (literals, calls):
        execute(source + "return 0.0; } }", expected)
    execute(OWNERSHIP, "4\n0\n日\n𐐀\n𐐀\n0\n")
    if target == "native":
        track(cli, work)
        execute(COUNTED_BYTES, "3\n3\n0\n1\n2\n0\n66\n")
        for start, end in ((-1, 1), (1, 0), (0, 2), (0, -1)):
            main.write_text("""class App {
  cut(text: string, start: int, end: int): string { return text.substring(start, end); }
  run() { console.log(this.cut("𐐀", %d, %d)); return 0.0; }
}""" % (start, end))
            for profile, flags in PROFILES:
                run(work, cli, "build", *flags)
                error = run(work, work / "out" / profile / "probe", status=1)
                assert "unhandled error" in error and "OutOfMemoryError" not in error, error
    view_checks(execute)
    query_parameters(execute, cli, work, target)

    execute('class App { size(s: string): int { return s.byteLength(); } '
            'run() { console.log(this.size("日")); return 0.0; } }', "3\n")
    if target == "native":
        ir = work / "bytes.ll"
        run(work, cli, "compile", "main.nx", "-o", ir)
        code = ir.read_text()
        assert "call i64 @naxus_string_bytes(" in code
        assert "@naxus_string_length(" not in code

    execute('class App { size(s: string): int { return s.length(); } '
            'run() { console.log(this.size("日")); return 0.0; } }', "1\n")
    if target == "js":
        module = (work / "out/release/main.mjs").read_text()
        assert "utf8Boundary" not in module and "scalarOffset" not in module
    else:
        ir = work / "length.ll"
        run(work, cli, "compile", "main.nx", "-o", ir)
        assert "call i64 @naxus_string_length(" in ir.read_text()
        symbols = run(work, "nm", work / "out/release/probe")
        for name in ("naxus_string_bytes", "naxus_string_char_at"):
            assert name not in symbols and name not in ir.read_text()
    previous = {path: path.read_bytes() for path in outputs}
    for expr, reason in (
        ("byteLength(1)", "unexpected string argument"),
        ("charAt()", "missing string argument"),
        ("charAt(0, 1)", "unexpected string argument"),
        ("charAt(0.0)", "charAt expects int"),
        ('charAt("0")', "charAt expects int"),
        ("charAt(true)", "charAt expects int"),
        ("charAt(9223372036854775808)", "integer literal out of range for int"),
    ):
        main.write_text('class App { run() { console.log("日".' + expr + '); return 0.0; } }')
        checked = run(work, cli, "check", status=1)
        assert reason in checked, (expr, checked)
        assert run(work, *editor, status=1).endswith(checked), expr
        for _, flags in PROFILES:
            assert run(work, cli, "build", *flags, status=1) == checked
            assert all(path.read_bytes() == data for path, data in previous.items())
    for expr in ("byteLength()", "charAt(0)"):
        main.write_text('class App { run() { let n = "日".' + expr + '; return 0.0; } }')
        run(work, cli, "check")
        run(work, *editor)
        run(work, cli, "build")
    print(target, "Debug/Release literals, runtime indexing, ownership, unused code and diagnostics passed")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    sdk = Path(sys.argv[1]).resolve()
    # Run the driver, editor and compiler from the same explicit SDK, even
    # when the invoking shell already points at a normal development SDK.
    os.environ["NAXUS_SDK"] = str(sdk)
    with TemporaryDirectory() as tmp:
        for target in ("native", "js"):
            verify(sdk / "bin/naxus", Path(tmp).resolve() / target, target)
        test_prefix(sdk, Path(tmp).resolve())
        check_readers(sdk, Path(tmp).resolve() / "private")
