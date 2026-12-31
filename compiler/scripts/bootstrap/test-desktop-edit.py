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


def build_probe(sdk, root, out, libs, opt, saving):
    # Only the adapter and observer use the hidden-window mode. Keep the
    # application's ordinary object and link inputs unchanged.
    probe = out / "probe"
    subprocess.run(["/usr/bin/clang", "-fobjc-arc", "-fmodules", "-Wall", "-Wextra", "-Werror",
                    opt, f"-fmodules-cache-path={root}/modules", "-I", sdk / "runtime",
                    HERE / ("desktop-save.m" if saving else "desktop-edit.m"), out / "main.o", *libs, "-o", probe],
                   cwd=out, check=True, timeout=60)
    return probe


def close_signatures(sdk, root):
    tools = runpy.run_path(str(HERE / "test-native-plan.py"))
    run, inputs = tools["run"], tools["inputs"]
    shutil.copytree(SOURCE, root, ignore=shutil.ignore_patterns("out", ".naxus", "documents"))
    (root / "documents").mkdir()
    shutil.copy2(SOURCE / "documents/kyoto.txt", root / "documents/kyoto.txt")
    note = root / "note-component.nx"
    original = note.read_text()
    hook = "onClose(): boolean { return this.guard(); }"
    assert original.count(hook) == 1
    # Use the supported asynchronous result type so the last case reaches
    # the Desktop check instead of failing generic task type validation.
    for invalid in ("onClose(): void {}", "onClose(value: int): boolean { return false; }",
                    "async onClose(): Future<int> { return 1; }"):
        note.write_text(original.replace(hook, invalid))
        run(root, "check", sdk=sdk, error="expected synchronous desktop root method onClose(): boolean")
    # A child method with the same spelling is not a second lifecycle hook.
    child = root / "file-component.nx"
    child.write_text(child.read_text().replace("  choose():", "  onClose(): boolean { return false; }\n  choose():"))
    # An uncaught Native error is distinct from returning false. The probe
    # initially withholds the file and then permits one successful retry.
    program = original.replace("private directory: DesktopDirectory",
                               "private directory: DesktopDirectory, private storage: Files")
    note.write_text("import { Files } from '@naxus/io/files';\n" + program.replace(hook, """
  onClose(): boolean {
    if (this.storage.readText("permit") == "yes") { return true; }
    return false;
  }
  onDestroy(): void { console.log("destroy-root"); }
"""))
    for mode, flags, opt in (("debug", [], "-O0"), ("release", ["--release"], "-O2")):
        out = root / mode
        direct = run(root, "build", root / "main.nx", sdk, out, *flags, compiler=True, sdk=sdk)
        ir = (out / "main.ll").read_text()
        assert ir.count("call i1 @NoteComponent.onClose$(") == 1 and "@FileComponent.onClose$(" not in ir
        probe = build_probe(sdk, root, out, inputs(direct), opt, True)
        (root / "permit").unlink(missing_ok=True)
        env = dict(os.environ, NX_END="error")
        env.pop("NX_SPLIT", None)
        result = subprocess.run([probe], cwd=root, env=env, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0 and "PASS error" in result.stdout, result
        assert result.stdout.splitlines().count("destroy-root") == 1, result
        print(mode, "PASS close signatures, root-only dispatch, Native error and retry", flush=True)


def exercise(sdk, root, saving=False):
    tools = runpy.run_path(str(HERE / "test-native-plan.py"))
    run, inputs = tools["run"], tools["inputs"]
    app = root / "note"
    if saving:
        shutil.copytree(SOURCE, app, ignore=shutil.ignore_patterns("out", ".naxus", "documents"))
        (app / "documents").mkdir()
        (app / "documents/osaka.txt").write_text("大阪")
        (app / "documents/ignored.md").write_text("その他")
        for i in range(6):
            (app / f"documents/z{i}.txt").write_text(str(i))
    else:
        shutil.copytree(HERE / "fixtures/desktop-edit", app)
        for name in ("naxus.toml", "transfer.nx"):
            shutil.copy2(SOURCE / name, app / name)
        (app / "documents").mkdir()
    sample = "".join(f"京都𠮷{i}\n" for i in range(40))
    (app / "documents/kyoto.txt").write_text(sample, encoding="utf-8-sig" if saving else "utf-8")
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
        assert ir.count("call void @ui_multiline(") == (2 if saving else 1)
        assert "call void @NoteComponent.edit$.string(" in ir
        assert "call ptr @nx_io_open_text(" in ir
        if saving:
            assert "call ptr @nx_io_write_text(" in ir
            assert "call ptr @ui_directory(" in ir and "call ptr @ui_directory_name(" in ir
            assert "@nx_desktop_pick(" in ir and "@nx_desktop_confirm(" in ir
            assert "call i1 @NoteComponent.onClose$(" in ir
            assert "i32 -5, label %close i32 -7, label %close" in ir
        assert "nx_desktop_document_" not in ir
        tools["shared_desktop"](exe)
        if saving:
            tools["shared_desktop"](sdk / "lib" / f"libnaxus_desktop{suffix}.a")
        probe = build_probe(sdk, root, out, libs, opt, saving)
        for stage in ("0", "4"):
            env = dict(os.environ, NX_UI_PAINT_STAGE=stage)
            env.pop("NX_END", None)
            env.pop("NX_SPLIT", None)
            if saving:
                (app / "documents/copy.txt").unlink(missing_ok=True)
                (app / "documents/osaka-new.txt").unlink(missing_ok=True)
            result = subprocess.run([probe], cwd=app, env=env,
                                    capture_output=True, text=True, timeout=20)
            assert result.returncode == 0 and ("PASS save" if saving else "PASS multiline") in result.stdout, result
            print(mode, stage, result.stdout.strip(), flush=True)
            if saving:
                result = subprocess.run([probe], cwd=app, env=dict(env, NX_SPLIT="1"),
                                        capture_output=True, text=True, timeout=20)
                assert result.returncode == 0 and "PASS async" in result.stdout, result
                print(mode, stage, result.stdout.strip(), flush=True)
                path = app / "documents/kyoto.txt"
                original = path.read_bytes()
                for event in ("close", "quit"):
                    result = subprocess.run([probe], cwd=app, env=dict(env, NX_END=event),
                                            capture_output=True, text=True, timeout=20)
                    assert result.returncode == 0 and "PASS close guard" in result.stdout, result
                    assert path.read_bytes() == original + "追記復旧".encode()
                    path.write_bytes(original)
                    print(mode, stage, event, result.stdout.strip(), flush=True)
                with TemporaryDirectory(dir=root) as empty:
                    (Path(empty) / "documents").mkdir()
                    result = subprocess.run([probe], cwd=empty, env=dict(env, NX_END="untitled"),
                                            capture_output=True, text=True, timeout=20)
                    assert result.returncode == 0 and "PASS save panel" in result.stdout, result
                    print(mode, stage, result.stdout.strip(), flush=True)


def directory_only(sdk, root):
    # The editor also calls @naxus/io directly. Exercise a subscription
    # without those calls so it cannot conceal an incomplete link plan.
    tools = runpy.run_path(str(HERE / "test-native-plan.py"))
    run, inputs = tools["run"], tools["inputs"]
    app = root / "browser"
    app.mkdir(parents=True)
    for file in ("main.nx", "naxus.toml"):
        shutil.copyfile(SOURCE / file, app / file)
    (app / "note.html").write_text("<p>{{ status }}</p>")
    (app / "note-component.nx").write_text("""import { DesktopDirectory } from '@naxus/desktop/desktop-directory';
@Component({ selector: "app-note", templateUrl: "./note.html" })
class NoteComponent {
  status: string = "";
  constructor(private directory: DesktopDirectory) {}
  onInit(): void {
    this.directory.watch("documents").subscribe(this, count => this.listed(count));
  }
  listed(count: int): void {
    if (count > 0) { this.status = this.directory.name(0); }
  }
}
""")
    run(app, "check", sdk=sdk)
    for mode, flags in [("debug", []), ("release", ["--release"])]:
        out = root / mode
        direct = run(app, "build", app / "main.nx", sdk, out, *flags, compiler=True, sdk=sdk)
        normal = run(app, "build", *flags, sdk=sdk)
        exe = app / "out" / mode / "text-editor"
        assert exe.read_bytes() == (out / "naxus").read_bytes()
        assert inputs(normal) == inputs(direct)
        assert any("libnaxus_host" in lib for lib in inputs(normal))
        ir = (out / "main.ll").read_text()
        assert "call ptr @ui_directory(" in ir and "call ptr @ui_directory_name(" in ir
        assert "call ptr @nx_io_open_text(" not in ir and "call ptr @nx_io_write_text(" not in ir
        assert b"NSURLSession" not in exe.read_bytes()
        print(mode, "PASS standalone directory subscription", flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    args = parser.parse_args()
    for removed in ("runtime/document", "packages/@naxus/desktop/document.nx"):
        assert not (args.sdk / removed).exists(), removed
    with TemporaryDirectory() as folder:
        exercise(args.sdk.resolve(), Path(folder) / "edit")
        exercise(args.sdk.resolve(), Path(folder) / "save", saving=True)
        close_signatures(args.sdk.resolve(), Path(folder) / "signatures")
        directory_only(args.sdk.resolve(), Path(folder) / "list")
