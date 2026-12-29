"""Verify compiler restrictions separately from final machine-code dependencies."""
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from standalone import BOARD, build


def verify(cli, root, qemu):
    main = root / "main.nx"
    ir = root / "app.ll"

    def compile_ir(*args, error=None):
        before = ir.read_bytes() if ir.exists() else None
        result = subprocess.run([cli, "compile", main, *args, "-o", ir], cwd=root,
                                text=True, capture_output=True, timeout=30)
        assert result.returncode == int(error is not None), result
        if error:
            assert error in result.stdout + result.stderr, result
            assert (ir.read_bytes() if ir.exists() else None) == before
        else:
            return ir.read_text()

    strict = ("--runtime", "none", "--no-extern")
    units = root / "units"

    def split(flags, accepted):
        result = subprocess.run([cli, "compile", main, "--emit-units", "2", *flags, "-o", units],
                                cwd=root, text=True, capture_output=True, timeout=30)
        assert result.returncode == int(not accepted), result
        if not accepted:
            assert "runtime required" in result.stdout, result
        return {p.name: p.read_bytes() for p in units.iterdir()}

    main.write_text("class App { run() { return 42.0; } }")
    for entry in ("host", "baremetal"):
        text = compile_ir("--entry", entry, *strict)
        assert "@naxus_run(" in text and "@main(" not in text and "declare " not in text
    for flags in ((), ("--no-extern",), ("--runtime", "none"), ()):
        compile_ir("--incremental", *flags)
    previous = split(strict, True)
    assert set(previous) == {".naxus-units", "unit0.ll", "unit1.ll"}

    def boot(expected, flags):
        for opt in ("-O0", "-O2"):
            elf = root / "virt.elf"
            build(cli, main, elf, "baremetal", opt, flags)
            try:
                subprocess.run(["qemu-system-aarch64", "-M", "virt", "-cpu", "cortex-a53",
                                "-nographic", "-monitor", "none", "-kernel", elf],
                               capture_output=True, timeout=2, check=True)
            except subprocess.TimeoutExpired as result:
                assert result.stdout == expected, (result.stdout, result.stderr)
                print("virt", opt, expected)
            else:
                raise AssertionError("expected CPU to wait after App.run")

    if qemu:
        obj = root / "host.o"
        harness = root / "host.c"
        harness.write_text("extern int naxus_run(double *);\n"
                           "int main(void) { double n = 0; return naxus_run(&n) || n != 42 || naxus_run(0) != -1; }")
        for opt in ("-O0", "-O2"):
            build(cli, main, obj, "host", opt, strict)
            subprocess.run(["clang", harness, obj, "-o", root / "host"], check=True)
            subprocess.run([root / "host"], check=True, timeout=5)
            print("host", opt, "42 and invalid output rejected")
        boot(b"!", strict)
    main.write_text('class App { run() { console.log("log"); return 42.0; } }')
    compile_ir("--incremental")
    for flag in (("--no-extern",), ("--runtime", "none")):
        assert split(flag, False) == previous
        compile_ir("--incremental", *flag, error="runtime required")
        compile_ir("--entry", "host", *flag, error="runtime required")
    compile_ir("--entry", "baremetal", error="runtime required")
    worker = root / "worker.nx"
    write_call = 'import { Worker } from "./worker.nx"; class App { constructor(private w: Worker) {} '
    write_call += "run(){ return this.w.read(); } }"
    main.write_text(write_call)
    methods = 'read(): double { return 42.0; } log(): double { console.log("log"); return 42.0; }'
    worker.write_text("class Worker { " + methods + " }")
    result = compile_ir("--entry", "host", *strict)
    assert "@puts(" not in result and "@Worker.log" not in result and "@Worker.read" in result
    worker.write_text("class Worker { " + methods.replace("return 42.0;", "return this.log();", 1) + " }")
    compile_ir("--entry", "host", *strict, error="runtime required")

    ffi = root / "board-ffi.nx"
    ffi.write_text('extern "C" function notify(): void;')
    main.write_text("import { notify } from './board-ffi.nx'; class App { run(){ notify(); return 42.0; } }")
    assert "@notify(" in compile_ir("--entry", "host", "--runtime", "none")
    compile_ir("--entry", "host", "--no-extern", error="extern disabled")
    compile_ir("--entry", "baremetal", error="external function unavailable on baremetal")
    compile_ir("--entry", "baremetal", "--async-driver", "clock", error="external function unavailable on baremetal")
    for path in BOARD.glob("*.nx"):
        shutil.copyfile(path, root / path.name)
    uart = compile_ir("--entry", "baremetal", "--runtime", "none")
    assert uart.count("declare void @nx_uart_write(ptr)") == 1 and "call void @nx_uart_write(" in uart
    if qemu:
        boot(b"Hello Naxus!", ("--runtime", "none"))
    compile_ir("--entry", "baremetal", "--no-extern", error="extern disabled")
    ffi.write_text("extern function nx_uart_write(text: int): void;")
    compile_ir("--entry", "baremetal", error="invalid extern signature nx_uart_write")
    print("host and baremetal entry, external ABI, cached and uncached restrictions passed")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    with TemporaryDirectory() as temp:
        verify(Path(sys.argv[1]).resolve() / "bin/naxus", Path(temp).resolve(), "--qemu" in sys.argv)
