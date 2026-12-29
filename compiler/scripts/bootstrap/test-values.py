"""Check value layouts, control flow and cleanup against independent Rust output."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from instrument import instrument

ROOT = Path(__file__).resolve().parents[2]
STAGE0 = ROOT / "target/debug/naxus"
CURRENT = ("debug", "release")
RUNTIME = ["runtime/naxus_rt.c", "runtime/naxus_list.c"]
TYPES = ROOT / "src"
TOKENS = """import { Token } from './token.nx';
import { TokenKind } from './token-kind.nx';
class App {
  run() {
    let tokens = new List<Token> {};
    let offsets = new Array<int, 12> {};
    for (let i = 0; i < offsets.length(); i = i + 1) {
      offsets[i] = i + 1;
      tokens.add(new Token { kind: TokenKind.Integer, start: i, end: offsets[i] });
    }
    let sum = 0;
    for (let j = 0; j < tokens.length(); j = j + 1) {
      if (tokens[j].kind == TokenKind.Integer) { sum = sum + tokens[j].end; }
    }
    return double(sum);
  }
}"""
NODES = """import { Node } from './node.nx';
import { NodeKind } from './node-kind.nx';
class App {
  run() {
    let nodes = new List<Node> {};
    nodes.add(new Node { right: 3, token: 7, kind: NodeKind.Binary, left: -1 });
    nodes.add(new Node { right: 8, token: 5, kind: NodeKind.Atom, left: 2 });
    let total = 0;
    for (let i = 0; i < nodes.length(); i = i + 1) {
      let item = nodes[i];
      if (item.kind == NodeKind.Binary) { total = total + item.right; }
      else { total = total + item.token; }
    }
    return double(total);
  }
}"""


CURSOR = """import { SyntaxError } from './syntax-error.nx';
object Cursor {
  private pos: int;

  advance(count: int): int {
    if (count > 160) { throw new SyntaxError { phase: "parse", offset: this.pos }; }
    let next = this.pos;
    if (count != 0) {
      this.pos = this.pos + 1;
      next = this.advance(count - 1);
    }
    return next;
  }
}"""
OBJECT = """import { Cursor } from './cursor.nx';
class App {
  run() {
    let session = new Cursor { pos: 3 };
    let first = session.advance(10);
    return double(first + session.advance(2));
  }
}"""


def run(*args, status=0):
    p = subprocess.run(args, capture_output=True, timeout=30, text=True)
    assert p.returncode == status, (args, p.returncode, p.stdout, p.stderr)
    return p.stdout, p.stderr


def generate(binary, entry, ir, ok, reason=None):
    output = ["-o", ir] if binary == STAGE0 else [ROOT / "packages", ir]
    stdout, stderr = run(binary, "compile", entry, *output, status=0 if ok else 1)
    assert ir.exists() == ok
    if reason:
        assert not ok and reason in stdout + stderr, (stdout, stderr)
    if ok:
        run("llvm-as", ir, "-o", "/dev/null")


def verify(tmp, source, status, case, profiles, reason=None):
    entry = tmp / "main.nx"
    entry.write_text(source)
    for profile in profiles:
        binary = STAGE0 if profile == "rust" else ROOT / "out" / profile / "compiler"
        ir = tmp / f"{case}-{profile}.ll"
        generate(binary, entry, ir, status is not None, reason)
        if status is None:
            continue
        if profile != "rust" and source == TOKENS:
            for fragment in ("br label %test", "icmp ult", "insertvalue", "extractvalue",
                             "call i32 @naxus_list_value_push", "call void @naxus_list_ptr_free"):
                assert fragment in ir.read_text(), fragment
        program = ir.with_suffix("")
        expected = "naxus: unhandled error\n" if status == 1 else ""
        level = "-O2" if profile == "release" else "-O0"
        run("clang", "-Wno-override-module", level, ir, *RUNTIME, "-o", program)
        assert run(program, status=status) == ("", expected)
        if profile == "debug":
            clang = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
            # Track both the LLVM allocation sites and calls from the C runtime.
            instrument(ir)
            run(*clang, "-Wno-override-module", "-O1", "-fsanitize=address", "-include",
                "scripts/track-alloc.h", ir, *RUNTIME, "scripts/track-alloc.c", "-o", program)
            assert run(program, status=status) == ("", expected + "live=0\n")


def check(tmp, profiles):
    for name in ("token", "token-kind", "node", "node-kind"):
        shutil.copy(next(TYPES.rglob(name + ".nx")), tmp)
    (tmp / "box.nx").write_text("struct Box<T> { value: T; }")
    (tmp / "point.nx").write_text("struct Point { x: int; }")
    cases = [
        ("class App { run() { let n = new Atomic<int>(40); n.fetchAdd(2, MemoryOrder.Relaxed); "
         "return double(n.load()); } }", 42),
        ("class App { run() { let n = new Atomic<int>(0); return double(n.load(MemoryOrder.Release)); } }", None),
        ("class App { run() { let n = new Atomic<int>(0); n.store(1, MemoryOrder.Acquire); return 0.0; } }", None),
        ("class App { run() { let n = new Atomic<int>(0); return double(n.compareExchange("
         "0, 1, MemoryOrder.Relaxed, MemoryOrder.SeqCst)); } }", None),
        ("class App { run() { let n = 4; let r = &mut n; *r = 42; return double(n); } }", 42),
        ("class App { run() { let n = 1; let p = &n; *p = 4; return double(n); } }", None),
        ("class App { bad(): Ref<int> { let n = 2; return &n; } run() { return 0.0; } }", None),
        ("import { Point } from './point.nx'; class App { run() { let xs = new List<Point> {}; "
         "xs.add(new Point { x: 7 }); let p = &mut xs[0]; xs.add(new Point { x: 9 }); return double(p.x); } }", None),
        ("class App { run() { let xs = [1, 2]; Thread.scope(scope => { let j = scope.spawn(() => { "
         "xs[0] = 9; return 1; }); j.join(); }); return 0.0; } }", None),
        ("class App { run() { let n = 0.1m + 0.2m; if (n == 0.30m) { return 42.0; } return 0.0; } }", 42),
        ("class App { pick<T>(x: T, y: T): T { return x; } "
         "run() { return double(this.pick(1, true)); } }", None),
        ("class App { pick<T>(x: T): T { return x; } "
         "run() { return double(this.pick<int>(true)); } }", None),
        ("class App { pick<T>(x: T): T { return hidden; } "
         "run() { let hidden = 5; return double(this.pick(hidden)); } }", None),
        ("import { Box } from './box.nx'; class App { run() { "
         "let x = new Box<int> { value: true }; return 0.0; } }", None),
        (TOKENS, 78),
        (NODES, 8),
        ("class App { run() { let a = [1, 2, 3]; return double(a[3]); } }", None),
        ("class App { run() { let n: int = 2; let a = [u8(1), n]; return 0.0; } }", None),
        ("class App { run() { return double(u8(1) << 8); } }", None),
        ("class App { run() { let n = 32; return double(u32(1) >> 32); } }", None),
        ("class App { run() { let n = 7; return double(u8(1) << n); } }", 128),
        ("class App { pair(x: u8): Array<u8, 2> { return [x, u8(8)]; } "
         "run() { let a = this.pair(u8(12)); let b = this.pair(u8(30)); "
         "return double(int(a[0]) + int(b[0])); } }", 42),
        ("class App { run() { let a = new Array<u8, 4096> {}; let n: int = 298; a[7] = u8(n); return double(int(a[7])); } }", 42),
        ("class App { run() { let a = new Array<u8, 4096> {}; let n: int = 42; a[7] = n; return 0.0; } }", None),
        ("class App { run() { let a = new List<int> {}; a.add(17); return double(a[0]); } }", 17),
        (TOKENS.replace("sum + tokens[j].end", "sum * 2 + tokens[j].start"), 243),
        (TOKENS.replace("offsets[i] = ", "offsets[i + 1] = "), 1),
        (TOKENS.replace("offsets[i] = ", "offsets[12] = "), None),
        (TOKENS.replace("i + 1;\n      tokens", "2.0;\n      tokens"), None),
        (TOKENS.replace("List<Token>", "List<int>"), None),
        (TOKENS.replace("List<Token>", "List<Token, int>"), None),
        (TOKENS.replace("TokenKind.Integer", "TokenKind.Absent"), None),
        (TOKENS.replace("start: i", "start: 2.0"), None),
        (TOKENS.replace("end: offsets[i]", "start: offsets[i]"), None),
        (TOKENS.replace("double(sum)", "double(j)"), None),
    ]
    shutil.copy(ROOT.parent / "tooling/src/diagnostic/syntax-error.nx", tmp)
    (tmp / "cursor.nx").write_text(CURSOR)
    moved = OBJECT.replace("let first", "let moved = session; let first")
    cases.extend([
        (OBJECT, 28),
        (OBJECT.replace("advance(10)", "advance(160)"), 72),
        (OBJECT.replace("advance(10)", "advance(161)"), 1),
        (moved.replace("session.advance", "moved.advance"), 28),
        (moved, None),
        (OBJECT.replace("session.advance(10)", "session.pos"), None),
        (OBJECT.replace("advance(10)", "advance(10.0)"), None),
    ])
    for case, (source, status) in enumerate(cases):
        verify(tmp, source, status, case, profiles)
    # Preserve the Rust-era results. ADR 0048 gives literals the element type
    # and checks their range. Narrowing an already typed value still wraps.
    array = "let a = new Array<u8, 4096> {}; a[7] = "
    literals = [
        ("let a = [u8(1), 2]; return double(int(a[1]));", None, "配列リテラルの要素", 2, None),
        (array + "42; return double(int(a[7]));", None, "添字への代入の型", 42, None),
        (array + "u8(298); return double(int(a[7]));", 42, None, None, "integer literal out of range for u8"),
        (array + "256; return 0.0;", None, "添字への代入の型", None, "integer literal out of range"),
    ]
    for index, (body, old, old_reason, current, reason) in enumerate(literals):
        source = "class App { run() { " + body + " } }"
        verify(tmp, source, current, f"literal-{index}", CURRENT, reason)
        if "rust" in profiles:
            verify(tmp, source, old, f"literal-{index}", ("rust",), old_reason)
    (tmp / "main.nx").write_text(moved)
    lines, _ = run(ROOT / "out/debug/compiler", "check", tmp / "main.nx", ROOT / "packages", status=1)
    assert lines.endswith("変数 `session` は所有権が移動済みのため参照できません\n"), lines
    # Propagate a throw through the recursive caller, after the first successful allocation.
    (tmp / "cursor.nx").write_text(CURSOR.replace("count > 160", "count == 2"))
    verify(tmp, OBJECT, 1, "recursive-error", profiles)
    print(f"{len(cases)+len(literals)+1} value and control-flow cases passed, including ASan and allocation checks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current-only", action="store_true")
    profiles = CURRENT if parser.parse_args().current_only else (*CURRENT, "rust")
    with TemporaryDirectory() as tmp:
        check(Path(tmp), profiles)
