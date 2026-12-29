"""Check nominal synchronous receivers with the installed development SDK."""
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import subprocess
import sys


FIXTURE = Path(__file__).parent / "fixtures/class-parameters"


def run(root, *args, status=0):
    result = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=45)
    assert result.returncode == status, result
    return result.stdout + result.stderr


def verify(sdk, root, target):
    cli = sdk / "bin/naxus"
    shutil.copytree(FIXTURE, root)
    (root / "naxus.toml").write_text('name="receivers"\nversion="1"\ntype="application"\n'
                                     f'entry="main.nx"\ntarget="{target}"\n')
    page = root / "security.nx"
    source = page.read_text()
    inspector = root / "inspector.nx"
    check = inspector.read_text()

    def execute(expected):
        run(root, cli, "check")
        for profile in ("debug", "release"):
            run(root, cli, "build", *(["--release"] if profile == "release" else []))
            out = root / "out" / profile
            command = ["node", out / "main.mjs"] if target == "js" else [out / "receivers"]
            assert run(root, *command).splitlines() == expected

    execute(["dirty", "clean"])
    page.write_text(source.replace("return false;", "return super.clean();"))
    execute(["clean", "clean"])
    page.write_text(source.replace("override clean(): boolean { return false; }", ""))
    execute(["clean", "clean"])
    page.write_text(source)
    # A caller only knows the base type. A separate subclass may have a
    # different implementation and its own constructor dependencies.
    editor = root / "editor.nx"
    original = editor.read_text()
    editor.write_text("import { BasePage } from './base-page.nx';\n" +
                      original.replace("class Editor ", "class Editor extends BasePage ")
                              .replace("  clean()", "  override clean()"))
    inspector.write_text(check.replace("Editable", "BasePage").replace("editable.nx", "base-page.nx"))
    execute(["dirty", "clean"])
    inspector.write_text(check)
    editor.write_text(original)
    base = root / "base-page.nx"
    parent = base.read_text()
    (root / "logger.nx").write_text('class Logger { ready(): boolean { console.log("logger"); return true; } }')
    (root / "auth.nx").write_text('class Auth { ready(): boolean { console.log("auth"); return false; } }')
    base.write_text("import { Logger } from './logger.nx';\n" +
                    parent.replace("class BasePage {", "class BasePage { constructor(private logger: Logger) {}")
                          .replace("return true;", "return this.logger.ready();"))
    page.write_text("import { Auth } from './auth.nx';\n" +
                    source.replace("implements Editable {", "implements Editable { constructor(private auth: Auth) {}")
                          .replace("return false;", "if (super.clean()) { return this.auth.ready(); } return true;"))
    execute(["logger", "auth", "dirty", "clean"])
    page.write_text(source)
    base.write_text(parent)
    contract = root / "editable.nx"
    declared = contract.read_text()
    (root / "readable.nx").write_text("interface Readable { clean(): boolean; }")
    (root / "writable.nx").write_text("interface Writable { save(): boolean; }")
    (root / "printable.nx").write_text("interface Printable { clean(): boolean; }")
    contract.write_text("import { Readable } from './readable.nx';\nimport { Writable } from './writable.nx';\n"
                        "interface Editable extends Readable, Writable {}")
    page.write_text("import { Printable } from './printable.nx';\n" +
                    source.replace("implements Editable {", "implements Editable, Printable { save(): boolean { return true; }"))
    editor.write_text(original.replace("implements Editable {", "implements Editable { save(): boolean { return false; }"))
    inspector.write_text(check.replace("Editable", "Readable").replace("editable.nx", "readable.nx"))
    execute(["dirty", "clean"])
    contract.write_text(declared)
    editor.write_text(original)
    inspector.write_text(check)
    page.write_text(source)
    for file, old, new, reason in (
        (page, " implements Editable", "", "Object:Editable"),
        (page, "override ", "", "expected override clean"),
        (page, " extends BasePage", "", "no base method to override"),
        (page, "override clean", "private override clean", "expected public method"),
        (inspector, "class Inspector {", "class Inspector { constructor(private e: Editable) {}", "DI"),
        (inspector, "page.clean()", "page.changePassword()", "unresolved method"),
        (inspector, "return page.clean();", "let xs = new List<Editable> {}; return page.clean();", "list"),
    ):
        before = file.read_text()
        assert old in before
        file.write_text(before.replace(old, new))
        for args in (("check",), ("build",), ("build", "--release"),
                     ("editor", root / "main.nx", "diagnostics", "0")):
            output = run(root, cli, *args, status=1)
            assert reason in output, (args, new, output)
        file.write_text(before)
    assert inspector.read_text() == check
    print(target, "dynamic receiver, super, inherited implementation and diagnostics passed")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        for target in ("native", "js"):
            verify(Path(sys.argv[1]).resolve(), Path(tmp) / target, target)
