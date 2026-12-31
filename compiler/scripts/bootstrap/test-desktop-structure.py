"""Guard the native entry, method owner, checked UI roots and link plan."""
from pathlib import Path
import re

SRC = Path(__file__).resolve().parents[2] / "src"
BUILD = "native/native-build.nx"
REACH = "native/linker/native-reachability.nx"
BINDINGS = "codegen/desktop/desktop-bindings.nx"
UI = "codegen/desktop/desktop-emitter.nx"
VIEWS = "codegen/desktop/desktop-views.nx"
INSTANCES = "desktop-core/src/instances.nx"
STORE = "runtime/naxus_desktop_store.h"
DELIVERIES = "desktop-core/src/deliveries.nx"
REQUESTS = "runtime/naxus_desktop_requests.m"
TREE = "runtime/naxus_ui_tree.h"
SCREEN = "runtime/naxus_desktop.m"
DIRECTORY = "runtime/naxus_desktop_directory.m"
LOOP = "runtime/naxus_macos_loop.h"
PLATFORM = "runtime/naxus_platform_macos.m"
RUNTIME = tuple(str(p.relative_to(SRC.parent)) for p in (SRC.parent / "runtime").rglob("*")
                if p.suffix in (".h", ".m", ".mm", ".inc", ".c"))
CHECK = "codegen/desktop/desktop-checks.nx"
METHODS = "semantic/body/object-methods.nx"
PROJECT = "driver/project-build.nx"
DRIVER = "driver/compiler-driver.nx"


def check_loop(files):
    # Panels can be modal. Delegate installation and fetching application
    # events belong exclusively to the common macOS loop.
    loop = files[LOOP]
    assert loop.count("[NSApp run]") == 1 and loop.count("NSApp.delegate = owner;") == 1
    for path in (key for key in files if key.startswith("runtime/") and key != LOOP):
        text = re.sub(r"//[^\n]*|/\*.*?\*/", "", files[path], flags=re.S)
        assert not re.search(r"\b(?:NSApp|sharedApplication\])\s*(?:\.\s*delegate\s*=(?!=)|setDelegate\s*:|run\s*\])"
                             r"|\b(?:nextEventMatchingMask|sendEvent)\s*:|\bNSApplicationMain\s*\(", text), path
        assert len(re.findall(r"\bnx_mac_run\s*\(", text)) == int(path in (SCREEN, PLATFORM)), path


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
    for path, terms, reason in GUARDS:
        assert all(term in files[path] for term in terms), reason
    assert "p.repeated(" not in files[CHECK]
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


# Independently change the source of each identity. A checked definition
# may select code, but must never select state, a receiver or a disposal.
GUARDS = [
    (CHECK, ["p.placement(k)", "p.base(site.file) + site.index == i", "node.lifetime"], "site"),
    (VIEWS, ['this.frame(steps[i]) + ", i32 " + id', 'this.frame(step) + ", i32 " + id', 'ptr %track'], "region"),
    (VIEWS, ['@ui_select(ptr %c, i32 " + owner', '@ui_read(ptr %c, i32 %owner'], "fields"),
    (VIEWS, ['@ui_bind_output(ptr %c, i32 " + owner + ", i32 %owner', 'step.source'], "output"),
    (BINDINGS, ['"subscribe", "i32 %owner', '@ui_owner(ptr %c)'], "subscription"),
    (UI, ["@ui_detach(ptr %c, i32 %owner)", "@ui_prune(ptr %c, ptr @dispose)"], "disposal"),
    (UI, ['this.sym.method(v, p, root, "onClose")', "targets.add(close)",
          'this.call(v, p, root, "onClose")', 'i32 -5, label %close i32 -7, label %close',
          'br i1 %aborted, label %statusCheck, label %decide',
          'br i1 %allow, label %accept, label %stay'], "root close decision"),
    (INSTANCES, ["row.parent == parent", "row.site == site", "row.key == key"], "identity"),
    # Never intercept a same-named application or server HTTP client.
    (BINDINGS, ['g.uiDeclaration(i, "desktop/http-client")', 'g.symbol(i, "HttpClient")',
                'if (client != "")', "if (op.startsWith(client))"], "desktop client resolution"),
    (DELIVERIES, ["entry.owner != owner", "entry.generation != generation", "entry.number == number", "this.remove(entries, i);"], "pending request"),
    (REQUESTS, ["live, generation, _generation, true", "takeRequest, s.deliveries, _number, _owner, generation",
                "retireRequest, s.deliveries, owner", "r.owner != s.current", "[r.task cancel]"], "transport"),
    (STORE, ["watch.generation, true", "watch.owner = s.current", "[watch cancel]"], "observer"),
    (STORE, ["nxSlot(s.current, slot)", "s.current = b.receiver", "s.current = b.owner"], "delivery"),
    (STORE, ["b.receiverGeneration, true", "b.generation, true", "invalidate, s.owners.rows"], "generation"),
    (BINDINGS, ['g.uiDeclaration(i, "desktop/desktop-directory")', 'g.symbol(i, "DesktopDirectory")',
                'if (op.startsWith(directory))'], "directory source"),
    (DIRECTORY, ["watch.owner = s.current", "watch.generation, true", "[directory stop]"], "directory lifetime"),
    (SCREEN, ["++part.connection", "@(part.connection)", "p.connection != [frame[3] unsignedIntegerValue]",
              "[old useBuffer:nil]", "[old disconnectInput]", "nxSlot(part.owner, slot.intValue)"], "pane lifetime"),
    (VIEWS, ['p.htmlPart(i).name == "textarea"', '@ui_multiline(ptr %c, i32 " + this.sym.id(binding)'], "editor binding"),
    (TREE, ["nxSlot(s.current, index)", "nxSlot(receiver, parent)"], "control"),
]


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("enable assertions")
    files = {str(p.relative_to(SRC)): re.sub(r"//[^\n]*", "", p.read_text())
             for p in SRC.rglob("*.nx") if not p.name.endswith(".test.nx")}
    for path in (INSTANCES, DELIVERIES, *RUNTIME):
        files[path] = (SRC.parent / path).read_text()
    assert not (SRC.parent / "runtime/document").exists()
    assert not (SRC.parent / "packages/@naxus/desktop/document.nx").exists()
    recipe = Path(__file__).with_name("build-workspace.py").read_text()
    assert "document/" not in recipe and "document_" not in recipe
    for path, source in files.items():
        assert "nx_desktop_document_" not in source and "nxNewDocumentEditor" not in source, path
    check_loop(files)
    violations = ["NSApp.delegate = self;", "[NSApp setDelegate:self];",
                  "[[NSApplication sharedApplication] setDelegate:self];",
                  "[NSApp nextEventMatchingMask:mask];", "[NSApp run];", "nx_mac_run(self);"]
    for violation in violations:
        try:
            check_loop({**files, DIRECTORY: files[DIRECTORY] + "\n" + violation})
        except AssertionError as err:
            assert str(err) == DIRECTORY
        else:
            raise AssertionError(violation)
    # Moving the loop to another translation unit must not bypass the guard.
    extra = "runtime/new_window.m"
    try:
        check_loop({**files, extra: "[NSApp nextEventMatchingMask:mask];"})
    except AssertionError as err:
        assert str(err) == extra
    else:
        raise AssertionError(extra)
    print(len(violations) + 1, "additional application loop mutations detected")
    check(files)
    mutations = 0
    for path, terms, reason in GUARDS:
        for term in terms:
            try:
                check({**files, path: files[path].replace(term, "definition")})
            except AssertionError as error:
                assert str(error) == reason, error
            else:
                raise AssertionError(term)
            mutations += 1
    print(mutations, "placement, lifetime and dispatch mutations detected")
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
