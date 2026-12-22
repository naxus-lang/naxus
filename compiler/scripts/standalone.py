"""Build a host object or a freestanding AArch64 ELF from main.nx."""
import argparse
import os
from pathlib import Path
from subprocess import check_output, run
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "scripts/m20/virt"

def command(*args):
    run(args, check=True)

def build(compiler, source, output, entry, opt, flags):
    bare = entry == "baremetal"
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        folder = Path(tmp)
        ir = folder / "app.ll"
        artifact = folder / ("app.elf" if bare else "app.o")
        command(compiler, "compile", source, "--entry", entry, *flags, "-o", ir)
        command("llvm-as", ir, "-o", os.devnull)
        if bare:
            command("clang", "--target=aarch64-none-elf", opt, "-nostdlib",
                    "-Wl,-T," + str(BOARD / "virt.ld"), BOARD / "start.S", ir, "-o", artifact)
            if b"NEEDED" in check_output(["llvm-readelf", "-d", artifact]):
                raise SystemExit("baremetal に動的依存があります")
        else:
            command("clang", opt, "-c", ir, "-o", artifact)
        if bare or "--no-extern" in flags:
            undefined = check_output(["llvm-nm", "-u", artifact], text=True)
            if undefined.strip():
                raise SystemExit("機械語の外部参照が残っています\n" + undefined)
        artifact.replace(output)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--compiler", type=Path, default=ROOT / "target/debug/naxus")
    parser.add_argument("--entry", choices=["host", "baremetal"], required=True)
    parser.add_argument("-O", choices=["0", "2"], default="2")
    parser.add_argument("-o", type=Path, required=True)
    parser.add_argument("--di-stack", action="store_true")
    parser.add_argument("--no-extern", action="store_true")
    parser.add_argument("--runtime", choices=["auto","none"])
    args = parser.parse_args()
    flags = []
    if args.di_stack:
        flags.append("--di-stack")
    if args.no_extern:
        flags.append("--no-extern")
    if args.runtime:
        flags.extend(["--runtime", args.runtime])
    build(args.compiler, args.source, args.o, args.entry, "-O" + args.O, flags)
