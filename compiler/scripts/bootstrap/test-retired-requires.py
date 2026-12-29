"""One migration diagnostic for source declarations. Test only the installed SDK."""
import os
from pathlib import Path
from publication_fixture import approve
import runpy
import shutil
import signal
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
public = runpy.run_path(str(HERE / "test-public-conditions.py"))
run, write = public["run"], public["write"]
session, position = public["session"], public["position"]
REMOVED = "NX2620 remove @Requires"
BODY = """class Reader {
  constant(): int { return 42; }
  logged(): int { console.log("called"); return this.constant(); }
  make(): int { return this.logged(); }
  unused(): int { console.log("unused"); return 0; }
}
"""


def diagnostics(sdk, project, file, source, edited=None):
    """Use the edited file as the diagnostic owner, also for unsaved changes."""
    editor = ("editor", file, "diagnostics", 0)
    text = run(sdk, project, *editor, tool="naxus-editor")
    assert "NX2620" not in text and "missing public implementation" not in text, text
    for mode in ("off", "reuse"):
        env = dict(os.environ, NAXUS_DAEMON=mode, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"))
        with session(sdk / "bin/naxus-lsp", project, env=env) as wire:
            assert not wire.update(file, opening=True)
            if edited:
                errors = wire.update(file, 2, edited)
                assert len(errors) == 1 and REMOVED in errors[0]["message"], errors
                assert errors[0]["range"]["start"] == position(edited.split("@Requires", 1)[0]), errors
                assert not wire.update(file, 3, source)


def migration(sdk, project, file, marker, annotation, consumer=None):
    original = file.read_text()
    text = original.replace(marker, annotation + " " + marker, 1)
    assert text != original
    diagnostics(sdk, project, file, original, text)
    write(file, text)
    prefix = text.split("@Requires", 1)[0]
    site = [str(file), str(prefix.count("\n") + 1), str(len(prefix.split("\n")[-1]) + 1)]
    for root in [project] + ([consumer] if consumer else []):
        for task in ("check", "build"):
            rows = run(sdk, root, task, error=REMOVED).splitlines()
            assert rows[:3] == site and REMOVED in rows[3], (root, task, rows)
        entry = file if root == project else root / "src/main.nx"
        rows = run(sdk, root, "editor", entry, "diagnostics", 0,
                   tool="naxus-editor", error=REMOVED).splitlines()
        assert rows[-4:-1] == site and REMOVED in rows[-1], rows
        if root == consumer:
            env = dict(os.environ, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"))
            with session(sdk / "bin/naxus-lsp", root, env=env) as wire:
                assert not wire.update(entry, opening=True)
                errors = wire.wait(file, None)
                assert len(errors) == 1 and REMOVED in errors[0]["message"], errors
                assert errors[0]["range"]["start"] == position(prefix), errors
    write(file, original)


def client(sdk, app):
    main = app / "src/main.nx"
    text = main.read_text()
    migration(sdk, app, main, "class App", "@Requires()")
    migration(sdk, app, main, "run()", '@Requires("os")')
    # A compiled method has no body here. Its implementation and runtime
    # receipt, not a source-level dependency promise, are the input.
    for name, result in [("constant", "42"), ("logged", "called\n42"), ("make", "called\n42")]:
        write(main, text.replace("make()", name + "()"))
        run(sdk, app, "check")
        for flags in ((), ("--release",)):
            run(sdk, app, "build", *flags)
            assert run(sdk, app, "run", *flags) == result, (app, name)
    write(main, "import { ApiApplication } from '@naxus/app';\n" +
          text.replace("class App", "@ApiApplication() class App"))
    for cmd in ("check", "build"):
        run(sdk, app, cmd, error="unavailable dependency Api -> tickets/Reader")
    write(main, text)


def modules(sdk, top):
    for source in (False, True):
        root = top / ("source" if source else "compiled")
        lib, app, out = public["fixture"](root / "ws")
        reader = lib / "src/reader.nx"
        write(reader, (public["EXTRA"] if source else "") + public["PLATFORM"] +
              "@Available(ApplicationKind.Cli)\n" + BODY)
        run(sdk, lib, "check")
        run(sdk, lib, "build")
        previous = out.read_bytes()
        assert b"Requires" not in previous and b"unused(): int;" in previous
        for marker, annotation in [("class Reader", "@Requires()"), ("constant()", "@Requires()"),
                                   ("logged()", '@Requires("os")'), ("unused()", "@Requires()")]:
            migration(sdk, lib, reader, marker, annotation, app)
            assert out.read_bytes() == previous
        run(sdk, lib, "build", "--release")
        client(sdk, app)
        registry = root / "registry"
        write(registry / ".naxus-registry", "local-retirement")
        (registry / "tickets").mkdir()
        run(sdk, lib, *approve(lib, registry))
        installed = root / "consumer"
        public["client"](installed, "1")
        run(sdk, installed, "install", "--registry", registry)
        package = installed / ".naxus/packages/tickets/1.0.0"
        assert (package / "src").exists() == source
        assert (package / "tickets.nxi.o").exists() != source
        assert (package / "tickets.nxi").read_bytes() == previous
        client(sdk, installed)
        print(root.name, "and workspace author, consumer, editor, LSP and runtime passed")


def official(sdk, root):
    clone = root / "sdk"
    shutil.copytree(sdk, clone)
    api = clone / "packages/@naxus/path/path.nx"
    text = api.read_text()
    app = root / "app"
    write(app / "naxus.toml", 'name="demo"\nversion="1"\nentry="main.nx"\n')
    write(app / "main.nx", """import { Path } from '@naxus/path/path';
class App {
  constructor(private path: Path) {}
  run(){ console.log(this.path.parent("/a/b")); return 0.0; }
}""")
    with patch.dict(os.environ, NAXUS_SDK=str(clone)):
        for marker in ("class Path", "parent(path:"):
            write(api, text.replace(marker, "@Requires() " + marker, 1))
            for task in ("check", "build"):
                assert str(api) in run(clone, app, task, error=REMOVED)
        write(api, text)
        assert run(clone, app, "run") == "/a"


def targets(sdk, root):
    main = root / "main.nx"
    cfg = root / "naxus.toml"
    write(cfg, 'name="demo"\nversion="1"\ntype="application"\nentry="main.nx"\ntarget="js"\n')
    write(root / "os-ffi.nx", 'extern "C" function probe(): CInt;')
    for code, reason in [
        ('import { Process } from "@naxus/process/process"; class App { constructor(private system: Process) {} '
         'run(){ let args = this.system.args(); console.log(args.length()); return 0.0; } }', "NX2604"),
        ("import { probe } from './os-ffi.nx'; class App { run(){ probe(); return 0.0; } }", "NX2602"),
    ]:
        write(main, code)
        for task in ("check", "build"):
            run(sdk, root, task, error=reason)
    for target in ("js", "native"):
        write(cfg, cfg.read_text().replace('target="js"', f'target="{target}"'))
        write(main, '// @Requires()\nclass App { run(){ console.log("@Requires"); return 0.0; } }')
        run(sdk, root, "check")
        run(sdk, root, "build")
        for annotation in ("@Requires()", '@Requires("os","os")', '@Requires("dom")'):
            write(main, "class App { " + annotation + " run(){ return 0.0; } }")
            run(sdk, root, "check", error=REMOVED)
        helper = root / "worker.nx"
        write(main, "import { Worker } from './worker.nx'; class App { constructor(private w: Worker) {} "
              "run(){ return this.w.work(); } }")
        write(helper, "class Worker { work(): double { return 0.0; } }")
        for marker in ("class Worker", "work()"):
            migration(sdk, root, helper, marker, "@Requires()")
        run(sdk, root, "build")
    record = runpy.run_path(str(HERE / "test-json-record.py"))
    for old in ("NoOs", "NoHeap", "NoRuntime"):
        write(main, f"@{old}() class App {{ run() {{ return 0.0; }} }}")
        run(sdk, root, "check", error="expected class")
        write(main, f"class App {{ @{old}() run() {{ return 0.0; }} }}")
        run(sdk, root, "check", error="unsupported method decorator " + old)
    write(root / "labels.nx", record["FIELDS"])
    write(main, record["JS"])
    for task in ("check", "build"):
        run(sdk, root, task, error="record JSON decode requires JS")
    print("target diagnostics and literal/comment controls passed")


if __name__ == "__main__":
    signal.alarm(180)
    if not __debug__:
        raise SystemExit("Enable assertions")
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp:
        top = Path(tmp).resolve()
        targets(sdk, top / "targets")
        official(sdk, top / "official")
        modules(sdk, top)
