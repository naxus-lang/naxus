"""Check module-scoped link inputs using the real macOS linker and both profiles."""
import os
import shutil
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def exercise(sdk, ws):
    app, package = ws / "app", ws / "tools"
    app.mkdir()
    src = package / "src"
    src.mkdir(parents=True)
    (ws / "naxus.workspace.toml").write_text('[packages]\napp="app"\ntools="tools"\n')
    (app / "naxus.toml").write_text('name="app"\nversion="1"\n[dependencies]\ntools="workspace:tools"\n')
    manifest = package / "naxus.toml"
    common = 'name="tools"\nversion="1"\n[libraries]\n'
    (src / "main.nx").write_text("""import { Module } from '@naxus/app';
import { Reader } from './reader.nx';
@Module({ exports: [Reader] }) class Tools {}""")
    (src / "first-ffi.nx").write_text('extern "C" function sample_answer(): CInt;')
    (src / "second-ffi.nx").write_text('extern "C" function sample_second(): CInt;')
    (src / "reader.nx").write_text("""import { sample_answer } from './first-ffi.nx';
import { sample_second } from './second-ffi.nx';
class Reader {
  first(): int { return int(sample_answer()); }
  second(): int { return int(sample_second()); }
}
""")
    main = app / "main.nx"
    program = """import { Reader } from 'tools';
class App {
  constructor(private reader: Reader) {}
  run() { console.log(this.reader.first() + this.reader.second()); return 0.0; }
}
"""
    main.write_text(program)
    env = dict(os.environ, NAXUS_SDK=str(sdk), NAXUS_BOOTSTRAP_TRACE="1")

    def build(mode, error=None):
        flags = ["--release"] if mode == "release" else []
        p = subprocess.run([sdk / "bin/naxus", "--package", "app", "build", *flags], cwd=ws, env=env,
                           capture_output=True, text=True, timeout=60)
        if error:
            assert p.returncode and error in p.stdout + p.stderr, p
            return p.stdout + p.stderr
        assert p.returncode == 0, p
        (row,) = [line.split("\t") for line in p.stderr.splitlines() if line.startswith("link\t")]
        return row

    # The two archives expose the same ABI with distinguishable results.
    def archive(name, value):
        folder = package / "vendor" / name
        folder.mkdir(parents=True)
        obj, output = ws / "sample.o", folder / "libsample.a"
        # Make -liconv a real dependency of the selected archive. Neither
        # candidate is supposed to pull in an independent unused library.
        text = f"""#include <iconv.h>
int sample_answer(void){{return {value};}}
int sample_second(void){{
    iconv_t cd = iconv_open("UTF-16LE", "UTF-8");
    if (cd == (iconv_t)-1) return -1;
    return iconv_close(cd) == 0 ? 2 : -1;
}}
"""
        subprocess.run(["/usr/bin/clang", "-x", "c", "-c", "-", "-o", obj], input=text, text=True, check=True)
        subprocess.run(["/usr/bin/ar", "-rcs", output, obj], check=True)
        return output

    a, b = archive("one", 40), archive("two", 50)
    for mode in ("debug", "release"):
        binary = ws / ".naxus/out/app" / mode / "app"
        for choice, expected in ((a, "42"), (b, "52")):
            rule = str(choice.relative_to(package))
            text = common + 'default=["missing.a"]\nwindows=["libpq.lib"]\n' + f'macos=["{rule}", "-liconv", "-liconv"]\n'
            manifest.write_text(text)
            row = build(mode)
            assert row.count(str(choice)) == 1 and row.count("-liconv") == 1, row
            assert subprocess.check_output([binary], text=True).strip() == expected
            assert manifest.read_text() == text and main.read_text() == program

        manifest.write_text(common + 'default=["libsample.a"]\n')
        error = build(mode, "ambiguous library")
        assert str(a) in error and str(b) in error and "relative path" in error, error
        manifest.write_text(common + 'default=["vendor/notthere/libsample.a"]\n')
        build(mode, "missing or invalid library")
        assert subprocess.check_output([binary], text=True).strip() == "52"
        main.write_text(program.replace("this.reader.first() + this.reader.second()", "1"))
        row = build(mode)
        assert not any("libsample.a" in arg for arg in row)
        main.write_text(program)
        manifest.write_text(common + 'default=["vendor/one/libsample.a", "-liconv"]\n')
        assert str(a) in build(mode)
        assert subprocess.check_output([binary], text=True).strip() == "42"
        print(mode, "selection, two reachable callers, unused imports, exact path, ambiguity and restoration passed")

        # Keep the external calls on the server. The same build emits JS
        # for the screen. Moving the service into that screen must fail.
        main.write_text("import { WebApplication } from '@naxus/app';\n"
                        "import { Shell } from './shell.nx';\n" +
                        program.replace("class App", "@WebApplication({ root: Shell }) class App"))
        (app / "index.html").write_text("<!doctype html><body><app-root></app-root></body>")
        (app / "shell.html").write_text('<button (click)="increment()">{{ count }}</button>')
        screen = app / "shell.nx"
        client = """@Component({ selector: "app-root", templateUrl: "./shell.html" })
class Shell {
  count: int = 0;
  increment(): void { this.count = this.count + 1; }
}
"""
        screen.write_text(client)
        row = build(mode)
        assert row.count(str(a)) == 1 and row.count("-liconv") == 1, row
        assert subprocess.check_output([binary], text=True).strip() == "42"
        module = binary.parent / "main.mjs"
        good = module.read_bytes()
        for item in (b"libsample", b"sample_answer", b"sample_second", b"first-ffi", b"iconv"):
            assert item not in good, item
        screen.write_text("import { Reader } from 'tools';\n" +
                          client.replace("  count:", "  constructor(private reader: Reader) {}\n  count:")
                                .replace("this.count + 1", "this.reader.first()"))
        reason = "NX2602 native FFI is unsupported for target js"
        failure = build(mode, reason)
        assert "link\t" not in failure and module.read_bytes() == good
        screen.write_text(client)
        build(mode)
        assert module.read_bytes() == good
        main.write_text(program)
        print(mode, "Web server links once, JS is isolated and rejects the same FFI, recovery passed")


def coff(sdk, root):
    # Use the compiler's real resolver, file reader and plan. Cross-compile the
    # archive fixtures only. Do not ask a Mach-O linker to link a COFF object.
    source = Path(__file__).resolve().parents[2] / "src/native/linker"
    for part in ("coff-library", "library-file", "native-plan", "native-input", "native-input-kind"):
        shutil.copy(source / f"{part}.nx", root)
    (root / "naxus.toml").write_text('name="probe"\nversion="1"\n')
    (root / "main.nx").write_text("""import { LibraryFile } from './library-file.nx';
import { NativePlan } from './native-plan.nx';
import { NativeInput } from './native-input.nx';
import { NativeInputKind } from './native-input-kind.nx';
import { Path } from '@naxus/path/path';
class App {
  constructor(private library: LibraryFile, private paths: Path) {}
  run() {
    let root = this.paths.canonical(".");
    let plan = new NativePlan { items: new List<NativeInput> {} };
    let first = this.library.resolve(root, "first/demo.lib");
    let other = this.library.resolve(root, "other/demo.lib");
    if (this.library.add(first, plan) == false) { return 1.0; }
    if (this.library.add(other, plan) == false) { return 1.0; }
    if (plan.count() != 2) { return 1.0; }
    if (plan.item(0).kind != NativeInputKind.CoffStatic) { return 1.0; }
    if (plan.item(1).kind != NativeInputKind.CoffImport) { return 1.0; }
    if (this.library.resolve(root, "demo.lib") != "") { return 1.0; }
    if (this.library.resolve(root, "missing/demo.lib") != "") { return 1.0; }
    if (this.library.add(root + "/bad.lib", plan)) { return 1.0; }
    if (plan.count() != 2) { return 1.0; }
    return 0.0;
  }
}
""")
    for folder in ("first", "other"):
        (root / folder).mkdir()
    (root / "sample.c").write_text("int answer(void){return 42;}")
    (root / "sample.def").write_text("LIBRARY sample.dll\nEXPORTS\nanswer\n")
    for cmd in (["clang", "--target=x86_64-windows-msvc", "-c", "sample.c", "-o", "sample.obj"],
                ["llvm-lib", "/out:first/demo.lib", "sample.obj"],
                ["llvm-dlltool", "-m", "i386:x86-64", "-d", "sample.def", "-l", "other/demo.lib"]):
        subprocess.run(cmd, cwd=root, check=True, timeout=30)
    (root / "bad.lib").write_bytes((root / "other/demo.lib").read_bytes()[:75])
    for mode, flags in (("debug", []), ("release", ["--release"])):
        subprocess.run([sdk / "bin/naxus", "build", *flags], cwd=root, check=True, timeout=60,
                       env=dict(os.environ, NAXUS_SDK=str(sdk)))
        log = subprocess.check_output([root / "out" / mode / "probe"], cwd=root, text=True, timeout=20)
        for note in ("ambiguous library", "relative path", "first/demo.lib", "other/demo.lib",
                     "missing or invalid library", "missing/demo.lib", "invalid or unsupported COFF library"):
            assert note in log, (note, log)
        print(mode, "COFF static/import plan, two exact paths, ambiguity, missing and truncated archive passed")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        exercise(Path(sys.argv[1]).resolve(), Path(folder).resolve())
    if "--coff" in sys.argv:
        with TemporaryDirectory() as folder:
            coff(Path(sys.argv[1]).resolve(), Path(folder).resolve())
