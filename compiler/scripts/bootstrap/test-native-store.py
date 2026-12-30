"""Typed transfer of a native handle to its original store. No database."""
from pathlib import Path
import os
from shutil import copytree
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "scripts/bootstrap/fixtures/pg-boundary/http-permit"


def verify(sdk, tmp):
    driver = sdk / "bin/naxus-compiler"
    source = copytree(ROOT / "examples/web", tmp / "web")
    copytree(SAMPLE, source, dirs_exist_ok=True)
    original = (source / "permit.nx").read_text()
    declarations = (source / "resource-ffi.nx").read_text()
    put = "nx_web_store(first, msg);"
    assert original.count(put) == 1

    def compile_case(label, body, ffi=declarations, error=None):
        (source / "permit.nx").write_text(body)
        (source / "resource-ffi.nx").write_text(ffi)
        ir = tmp / (label + ".ll")
        result = subprocess.run([driver, "compile", source/"main.nx", sdk/"packages", ir],
                                env=dict(os.environ, NAXUS_SDK=str(sdk)),
                                cwd=tmp, timeout=20, text=True, capture_output=True)
        message = result.stdout + result.stderr
        if error is None:
            assert result.returncode == 0, (label, message)
            return ir.read_text()
        assert result.returncode == 1 and not ir.exists() and message.strip(), (label, message)
        assert error in message, (label, message, error)

    ir = compile_case("store", original)
    assert "ptr @strdup, ptr @free)" in ir and ir.count("declare void @free(ptr)") == 1
    assert "store ptr null, ptr %handle" in ir.split("call void @nx_web_store(")[0][-100:]
    assert "@PQ" not in ir
    for label, change, error in (
        ("reuse", put + " unsafe { copy = cCopyOwned(msg); }", "already moved"),
        ("double", put + " " + put, "already moved"),
        ("nullable", put + " if (msg == null) { return copy; }", "already moved"),
        ("conditional", "if (divisor == 1) { " + put + " } " + put, "already moved"),
        ("loop", "for (let i = 0; i < 2; i = i + 1) { " + put + " }", "across loop"),
        ("wrong-type", "nx_web_store(first, first);", "type mismatch"),
        ("wrong-owner", 'let other = nx_web_acquire(2, 1, 0, end); if (other == null) { return ""; } '
                        'nx_web_store(other, msg);', "different native store owner"),
        ("copy", "let other = msg; " + put, "cannot copy C resource"),
    ):
        compile_case(label, original.replace(put, change), error=error)
    compile_case("no-check", original.replace('if (msg == null) { return "missing"; }', ''),
                 error="check nullable")
    compile_case("direct", original.replace("nx_web_take, nx_web_store", "strdup, nx_web_store")
                 .replace('nx_web_take(first, "ok")', 'strdup("ok")'), error="missing native take")
    compile_case("loan", original.replace("nx_web_take, nx_web_store", "nx_web_take, nx_web_store, view")
                 .replace(put, "let viewOf = view(msg); " + put + " copy = cCopy(viewOf);"),
                 declarations + '@BorrowedFrom("m")\nextern "C" function view(m: NativeHandle<Message>): CStr;\n',
                 "still borrowed")
    for label, bad in (
        ("unknown", declarations.replace('@TakeOrOpen("strdup")', '@TakeOrOpen("notDeclared")')),
        ("bad-type", declarations.replace('strdup(s: CStr)', 'strdup(s: CSize)')),
        ("bad-pair", declarations.replace('@Store("nx_web_take")', '@Store("strdup")')),
        ("nullable-factory", declarations.replace('strdup(s: CStr): NativeHandle<Message>?;',
                                                  'strdup(s: CStr): NativeHandle<Message>;')),
    ):
        compile_case(label, original, bad, "")
    borrower = original.replace("nx_web_take, nx_web_store", "Message, nx_web_take, nx_web_store").replace(
        "nx_web_now, nx_web_wait_io", "RequestPermit, nx_web_now, nx_web_wait_io")
    borrower = borrower.replace(put, "this.stash(first, msg);").replace("class Permit {", """class Permit {
  stash(first: NativeHandle<RequestPermit>, msg: NativeHandle<Message>): void {
    nx_web_store(first, msg);
  }
""")
    (source / "main.nx").write_text(borrower.replace("class Permit", "class App").replace(
        "  check(divisor:", "  run() { console.log(this.check(1)); return 0.0; }\n  check(divisor:"))
    compile_case("borrowed-store", original, error="wrong native store")
    print("native store: checked transfer, 16 invalid programs rejected before IR")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O")
    with TemporaryDirectory() as directory:
        verify(Path(sys.argv[1]).resolve(strict=True), Path(directory))
