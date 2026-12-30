"""Compare normal project builds with a hidden, instrumented AppKit run."""
import argparse
import os
from pathlib import Path
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1] / "examples/text-editor"


def exercise(sdk, root):
    tools = runpy.run_path(str(HERE / "test-native-plan.py"))
    run, inputs = tools["run"], tools["inputs"]
    app = root / "note"
    shutil.copytree(HERE / "fixtures/desktop-edit", app)
    for name in ("naxus.toml", "transfer.nx"):
        shutil.copy2(SOURCE / name, app / name)
    (app / "documents").mkdir()
    (app / "documents/kyoto.txt").write_text("".join(f"京都𠮷{i}\n" for i in range(40)))
    run(app, "check", sdk=sdk)
    for mode, flags, suffix, opt in (("debug", [], "_debug", "-O0"),
                                     ("release", ["--release"], "", "-O2")):
        out = root / mode
        result = run(app, "build", app / "main.nx", sdk, out, *flags, compiler=True, sdk=sdk)
        normal = run(app, "build", *flags, sdk=sdk)
        exe = app / "out" / mode / "text-editor"
        assert exe.read_bytes() == (out / "naxus").read_bytes()
        libs = inputs(result)
        assert libs == inputs(normal)
        assert libs.count(str(sdk / "lib" / f"libnaxus_desktop{suffix}.a")) == 1
        ir = (out / "main.ll").read_text()
        assert ir.count("call i32 @ui_run(ptr @desktop_event)") == 1
        assert ir.count("call void @ui_multiline(") == 1
        assert "call void @NoteComponent.edit$.string(" in ir
        assert "call ptr @nx_io_open_text(" in ir
        assert "nx_desktop_document_" not in ir
        symbols = subprocess.check_output(["/usr/bin/nm", exe], text=True)
        assert "_nx_desktop_document_" not in symbols
        probe = out / "probe"
        # Reuse the normal application object. Only the adapter and observer
        # here are built with activation and window ordering disabled.
        subprocess.run(["/usr/bin/clang", "-fobjc-arc", "-fmodules", "-Wall", "-Wextra", "-Werror",
                        opt, f"-fmodules-cache-path={root}/modules", "-I", sdk / "runtime",
                        HERE / "desktop-edit.m", out / "main.o", *libs, "-o", probe],
                       cwd=out, check=True, timeout=60)
        for stage in ("0", "4"):
            result = subprocess.run([probe], cwd=app, env=dict(os.environ, NX_UI_PAINT_STAGE=stage),
                                    capture_output=True, text=True, timeout=20)
            assert result.returncode == 0 and "PASS multiline" in result.stdout, result
            print(mode, stage, result.stdout.strip(), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        exercise(args.sdk.resolve(), Path(folder))
