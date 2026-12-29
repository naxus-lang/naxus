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

    def execute(expected, folder=root):
        run(folder, cli, "check")
        for profile in ("debug", "release"):
            run(folder, cli, "build", *(["--release"] if profile == "release" else []))
            out = folder / "out" / profile
            command = ["node", out / "main.mjs"] if target == "js" else [out / "receivers"]
            assert run(folder, *command).splitlines() == expected

    execute(["dirty", "clean"])
    # Discovering a second receiver must not insert its declarations
    # between the parameter slots of the method being resolved.
    entry = root / "main.nx"
    main = entry.read_text()
    entry.write_text(main.replace("check(this.page)", 'check("a", this.page, this.page)')
                         .replace("check(this.other)", 'check("b", this.other, this.page)'))
    inspector.write_text("import { BasePage } from './base-page.nx';\n" +
                         check.replace("check(page: Editable)", "check(label: string, page: Editable, base: BasePage)")
                              .replace("let same = page;", 'if (label == "") { return false; } '
                                       'if (base.clean()) { return true; } let same = page;'))
    execute(["dirty", "clean"])
    entry.write_text(main)
    inspector.write_text(check)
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
    (root / "writable.nx").write_text("interface Writable { clean(value: int): boolean; }")
    for args in (("check",), ("editor", root / "main.nx", "diagnostics", "0")):
        assert "conflicting interface method clean" in run(root, cli, *args, status=1)
    contract.write_text(declared)
    editor.write_text(original)
    inspector.write_text(check)
    page.write_text(source)
    observer = "class Inspector { private events = new Subject<int>(); hold(page: Editable): void { "
    for file, old, new, reason in (
        (page, " implements Editable", "", "Object:Editable"),
        (page, "override ", "", "expected override clean"),
        (page, " extends BasePage", "", "no base method to override"),
        (page, "override clean", "private override clean", "expected public method"),
        (page, "override clean()", "override clean(value: int)", "override signature mismatch clean"),
        (inspector, "class Inspector {", "class Inspector { override orphan(): void {}",
         "no base method to override orphan"),
        (inspector, "class Inspector {", "class Inspector { constructor(private e: Editable) {}", "DI"),
        (inspector, "page.clean()", "page.changePassword()", "unresolved method"),
        (inspector, "return page.clean();", "let xs = new List<Editable> {}; return page.clean();", "list"),
        (inspector, "class Inspector {", "class Inspector { private kept: Editable;", "unsupported service field"),
        (inspector, "class Inspector {", "class Inspector { leak(page: Editable): Editable { return page; }",
         "unsupported result Editable"),
        (inspector, "class Inspector {", "class Inspector { async launch(page: Editable): Future<int> { return 0; }",
         "unsupported parameter Editable"),
        (inspector, "class Inspector {", observer + "this.events.subscribe(page, n => page.clean()); }", "expected this"),
        (inspector, "class Inspector {", observer + "this.events.subscribe(this, n => this.verify(page)); }",
         "undefined variable page"),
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
    # Rename the whole chain, including both backends' selected operations.
    # A router or a particular user-defined class must never be required.
    relocated = root.with_name(target + "-shipment")
    relocated.mkdir()
    shutil.copyfile(root / "naxus.toml", relocated / "naxus.toml")
    for path in FIXTURE.glob("*.nx"):
        code = path.read_text()
        name = path.name
        for old, new in (("inspector.nx", "dispatch-gate.nx"), ("editable.nx", "shippable.nx"),
                         ("security.nx", "parcel.nx"), ("editor.nx", "crate.nx"), ("base-page.nx", "container.nx")):
            name = name.replace(old, new)
            code = code.replace(old, new)
        for old, new in (("Inspector", "DispatchGate"), ("Editable", "Shippable"),
                         ("Security", "Parcel"), ("Editor", "Crate"), ("BasePage", "Container"),
                         ("check(", "approveShipment("), ("verify(", "review("), ("clean(", "ready(")):
            code = code.replace(old, new)
        (relocated / name).write_text(code)
    execute(["dirty", "clean"], relocated)
    dependency_direction(sdk, root)
    print(target, "dynamic receiver, super, inherited implementation and diagnostics passed")


def dependency_direction(sdk, root):
    entry = root / "main.nx"
    owner = root / "collector.nx"
    cli = sdk / "bin/naxus"
    source = """import { Collector } from './collector.nx';
class App {
  run() {
    let local = new Collector { total: 1 };
    console.log(local.count());
    return 0.0;
  }
}
"""
    entry.write_text(source)
    collector = "object Collector { private total: int; %s count(): int { return this.total; } }"
    owner.write_text(collector % "")
    run(root, cli, "check")
    for exported, file, use in (
            ("Security", "security", "private page: Port;"),
            ("Security", "security", "private pages: List<Port>;"),
            ("Security", "security", "read(page: Port): boolean { return page.clean(); }"),
            ("Security", "security", "read(): Port { throw new Port {}; }"),
            ("Security", "security", "read(): void { let list = new List<Port> {}; }"),
            ("Security", "security", "read(): void { let feed = new Subject<Port>(); }"),
            ("Editable", "editable", "read(page: Port): boolean { return page.clean(); }"),
            ("Editable", "editable", "private feed: Observable<Port>;")):
        owner.write_text(f"import {{ {exported} as Port }} from './{file}.nx';\n" + collector % use)
        reason = "object cannot depend on class or interface " + exported
        diagnostics = run(root, cli, "check", status=1)
        assert reason in diagnostics and str(owner) in diagnostics, (use, diagnostics)
        for command in (("build",), ("build", "--release")):
            assert reason in run(root, cli, *command, status=1), use
        for binary in ("naxus", "naxus-editor"):
            report = run(root, sdk / "bin" / binary, "editor", entry, "diagnostics", "0", status=1)
            assert reason in report and str(owner) in report, (use, report)
    owner.write_text(collector % "")
    run(root, cli, "check")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        for target in ("native", "js"):
            verify(Path(sys.argv[1]).resolve(), Path(tmp) / target, target)
