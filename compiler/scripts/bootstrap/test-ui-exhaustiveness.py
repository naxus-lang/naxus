"""Build real compiler mutations in an isolated workspace, never in the checkout."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
prepare = runpy.run_path(str(HERE / "test-ui-roles.py"))["prepare"]
CHECKS = ("template/web-checks.nx", "codegen/html/html-checks.nx", "codegen/desktop/desktop-checks.nx")
EMITTERS = ("codegen/js/js-emitter.nx", "codegen/html/html-views.nx", "codegen/desktop/desktop-emitter.nx")


def replace(path, source, target):
    text = path.read_text()
    assert text.count(source) == 1, (path, source)
    path.write_text(text.replace(source, target))


def trace(path, method, tag):
    text = path.read_text()
    start = text.index(f"  {method}(")
    pos = text.index(" {\n", start) + 3
    path.write_text(text[:pos] + f'    console.log("probe-{tag}");\n' + text[pos:])


def run(root, *command, bad=False):
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=180)
    assert result.returncode == int(bad), (command, result)
    return result.stdout


def verify(sdk, root):
    compiler = root / "compiler"
    src = compiler / "src"
    compiler.mkdir()
    shutil.copytree(ROOT / "compiler/src", src)
    shutil.copy(ROOT / "compiler/naxus.toml", compiler)
    shutil.copytree(ROOT / "tooling", root / "tooling", ignore=shutil.ignore_patterns(".naxus", "out"))
    # The instrumented compiler also checks the legacy JS fixtures.
    shutil.copyfile(HERE / "fixtures/comparison/application-target.nx",
                    root / "tooling/src/project/application-target.nx")
    (root / "naxus.workspace.toml").write_text('[packages]\ncompiler="compiler"\ntooling="tooling"\n')
    replace(src / "template/ui-role.nx", "  Unknown;", "  Probe;\n  Unknown;")
    replace(src / "template/template-tree.nx", "return UiRole.Heading;", "return UiRole.Probe;")
    # h1 must reach the HTML checker, h2 is rejected by the DOM checker.
    replace(src / CHECKS[0], "  checkTwoWay(", '  probe(name: string): string { if (name == "h1") { return "element"; } return ""; }\n  checkTwoWay(')
    arms = ['      .Probe => { return this.probe(name); }\n',
            '      .Probe => { return ""; }\n', '      .Probe => { return ""; }\n']
    for path, arm in zip(CHECKS, arms):
        replace(src / path, "      .Unknown =>", arm + "      .Unknown =>")
    for i, (path, arm) in enumerate(zip(CHECKS, arms)):
        original = (src / path).read_text()
        replace(src / path, arm, "")
        dest = root / f"omitted-{i}"
        log = run(root, sdk / "bin/naxus-compiler", "build", src / "main.nx", sdk, dest, bad=True)
        assert path in log and "incomplete match, missing Probe" in log, log
        assert not (dest / "naxus").exists()
        (src / path).write_text(original)
        print("omission rejected", path, flush=True)
    for label, check, emitter in zip(("web", "html", "desktop"), CHECKS, EMITTERS):
        trace(src / check, "check", label)
        trace(src / emitter, "emit", "emit-" + label)
    run(root, sdk / "bin/naxus-compiler", "build", src / "main.nx", sdk, root / "explicit")
    copy = root / "sdk"
    shutil.copytree(sdk, copy)
    shutil.copyfile(root / "explicit/naxus", copy / "bin/naxus-compiler")
    cli = copy / "bin/naxus"
    for name, tags, reason in (("web", ["web"], "unsupported Web binding: h2"),
                               ("desktop", ["desktop"], "unsupported desktop binding: element h1"),
                               ("html", ["web", "html"], "unsupported element h1")):
        app, page = prepare(root, name)
        markup = page.read_text()
        if name == "web":
            page.write_text(markup.replace("h1>", "h2>"))
        for args in [("check",), ("editor", page, "diagnostics", "0"), ("build",)]:
            error = run(app, cli, *args, bad=True)
            assert f"{page}\n1\n2\n" in error and reason in error and "probe-emit" not in error, error
        # Use an accepted role to keep the remaining component graph unchanged.
        page.write_text(markup.replace("h1>", "p>"))
        if name == "html":
            report = run(app, cli, "check", "--ssr-source")
            assert "probe-emit-html" in report and "probe-emit-web" not in report
        for args in [("check",), ("editor", page, "diagnostics", "0"), ("build",)]:
            data = run(app, cli, *args)
            calls = [line[6:] for line in data.splitlines() if line.startswith("probe-")]
            assert set(calls) == set(tags + (["emit-" + tag for tag in tags] if args[0] == "build" else [])), calls
            if args[0] == "build":
                for tag in tags:
                    assert calls.count("emit-" + tag) == 1
                assert calls == sorted(calls, key=lambda op: op.startswith("emit-"))
        print(name, "explicit rejection, check/editor/build targets verified", flush=True)
    app = root / "plain"
    app.mkdir()
    (app / "naxus.toml").write_text('name="plain"\nversion="1"\n')
    (app / "main.nx").write_text("class App { run(){return 0.0;} }")
    for args in [("check",), ("editor", app / "main.nx", "diagnostics", "0"), ("build",)]:
        assert "probe-" not in run(app, cli, *args)
    print("no UI calls in plain native app")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    os.environ.pop("NAXUS_SDK", None)
    with TemporaryDirectory() as temp:
        verify(Path(sys.argv[1]).resolve(), Path(temp).resolve())
