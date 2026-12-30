"""Guard the native entry, method owner, checked UI roots and link plan."""
from pathlib import Path
import re

SRC = Path(__file__).resolve().parents[2] / "src"
BUILD = "native/native-build.nx"
REACH = "native/linker/native-reachability.nx"
BINDINGS = "codegen/desktop/desktop-bindings.nx"
UI = "codegen/desktop/desktop-emitter.nx"
CHECK = "codegen/desktop/desktop-checks.nx"
METHODS = "semantic/body/object-methods.nx"
PROJECT = "driver/project-build.nx"
DRIVER = "driver/compiler-driver.nx"


def check(files):
    desktop = "\n".join(code for name, code in files.items() if name.startswith("codegen/desktop/"))
    assert not re.search(r"@main\(|@naxus_main|DesktopMethods|@m(?:\d+|\")", desktop), "second entry or method"
    for op in ("binary", "local", "argument", "insert", "extract", "raise", "native:"):
        assert not re.search(r'\bop == "' + op + r'"', desktop), "instruction copy"
    assert not re.search(r"@(?:nx_io_|ui_(?:log|add|less|contains|truth))", desktop), "instruction copy"
    assert "call.declaration" in files[CHECK] and "call.source" in files[CHECK], "resolved handler"
    assert "this.reach.roots(v, roots, true)" in files[UI] and "targets.add(steps[i].slot)" in files[UI], "roots"
    assert "this.choices.possible(values, values[arg].left, fuel, exports)" in files[REACH], "callback arguments"
    assert "this.callbackFor(v, slot" in files[BINDINGS] and "this.format.symbol(target)" in files[BINDINGS], "typed target"
    assert "let nativeRows = graph.desktop();" in files[METHODS], "component layouts"
    assert "this.header.failureSlot()" in files[BINDINGS] and "this.header.disposeError()" in files[BINDINGS], "failure ABI"
    project = files[PROJECT]
    assert "let ir = this.emitter.configured(values, result, 1, false, ExternalPolicy.Default, true);" in project and 'return ir + " " + bindings;' in project, "native generation"
    assert "this.application(values, result, bindings)" in project, "project bindings"
    assert "this.projects.application(values, result, outcome.module)" in files[DRIVER], "direct bindings"
    plan = files[BUILD].split("  inputs(")[1].split("  linked(")[0]
    steps = ["this.selection.collect(", "this.selection.objects(", "this.runtime.select(",
             "if (desktop)", "this.runtime.desktop(", "this.info.pointsToFile("]
    assert all(token in plan for token in steps), "plan composition"
    assert [plan.index(t) for t in steps] == sorted(plan.index(t) for t in steps), "plan composition"
    assert plan.count("desktop)") == 1 and "new NativePlan" not in plan, "plan replacement"
    for name in (PROJECT, DRIVER):
        assert "runtime.desktop" not in files[name] and "libnaxus_desktop" not in files[name], "plan bypass"


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    files = {str(p.relative_to(SRC)): re.sub(r"//[^\n]*", "", p.read_text())
             for p in SRC.rglob("*.nx") if not p.name.endswith(".test.nx")}
    check(files)
    for file, old, new, reason in [
        (UI, "@desktop_event(", "@main(", "second entry or method"),
        (UI, "class DesktopEmitter", "class DesktopMethods", "second entry or method"),
        (BINDINGS, 'op == "store"', 'op == "binary"', "instruction copy"),
        (CHECK, "call.declaration", "0", "resolved handler"),
        (UI, "targets.add(steps[i].slot)", "targets.add(1)", "roots"),
        (REACH, "fuel, exports)", "fuel, empty)", "callback arguments"),
        (BINDINGS, "this.format.symbol(target)", "target", "typed target"),
        (METHODS, "let nativeRows = graph.desktop();", "let nativeRows = false;", "component layouts"),
        (BINDINGS, "this.header.disposeError()", '""', "failure ABI"),
        (PROJECT, 'return ir + " " + bindings;', "return bindings;", "native generation"),
        (PROJECT, "this.application(values, result, bindings)", "bindings", "project bindings"),
        (DRIVER, "this.projects.application(values, result, outcome.module)", "outcome.module", "direct bindings"),
        (BUILD, "this.selection.collect(", "this.skip(", "plan composition"),
        (BUILD, "this.info.pointsToFile(", "this.info.isMissing(", "plan composition"),
        (BUILD, "this.runtime.select(", "this.skip(", "plan composition"),
        (BUILD, "if (desktop)", "plan = new NativePlan {}; if (desktop)", "plan replacement"),
        (DRIVER, "class CompilerDriver", 'class CompilerDriver { name = "libnaxus_desktop"; }', "plan bypass"),
    ]:
        assert old in files[file]
        try:
            check({**files, file: files[file].replace(old, new)})
        except AssertionError as error:
            assert str(error) == reason, error
        else:
            raise AssertionError((file, reason))
    print("native method ownership, UI dispatch, link plan and 17 negative controls passed")
