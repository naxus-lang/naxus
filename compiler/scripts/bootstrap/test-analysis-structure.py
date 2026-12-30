"""Enforce the analysis boundary separately from end-to-end diagnostics."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2] / "src"


def dependencies(files, entry):
    pending = [entry]
    seen = set()
    while pending:
        source = pending.pop()
        if source in seen:
            continue
        seen.add(source)
        yield source
        for target in re.findall(r"""\bfrom\s*['"]([.][^'"]+)['"]""", files[source]):
            imported = (ROOT / source).parent / target
            pending.append(str(imported.resolve().relative_to(ROOT)))


def check(files):
    # A normal parameter is checked by its declaration and dispatched from
    # the passed operand. Application and framework names are not contracts.
    receivers = "\n".join(source for path, source in files.items()
                          if path.startswith(("semantic/body/", "semantic/di/")))
    assert not re.search(r'"[^"\n]*\b(Security|BasePage|Editable|Inspector|canDeactivate|canLeave|'
                         r'approveShipment|DispatchGate|Tally|Scorer|IoStatus)\b[^"\n]*"', receivers), "receiver name exception"
    contracts = files["semantic/di/class-contracts.nx"]
    assert "g.edge(i)" in contracts and "this.root(g, edge.target)" in contracts, "resolved dependency"
    assert "this.contracts.objectImports(" in files["semantic/di/scope-dependencies.nx"], "object dependency"
    assert "dispatch.bind(" in files["semantic/body/method-body.nx"], "receiver dispatch"
    entry = "driver/analysis-policy.nx"
    front = files["driver/front-end.nx"]
    policy = files[entry]
    for name in ("cli/project-cli.nx", "cli/editor-cli.nx"):
        adapter = files[name]
        assert "this.input.project(" in adapter and "this.input.entry(" in adapter, name
        assert not re.search(r"\b(ModuleBuild|ModuleCheck|PublicModules|AnalysisEntry|Loader)\b"
                             r"|\.resolve(Project)?\(|\.config\.entry\(|\.contains\(\"Module\"\)", adapter), name
    assert "this.resolver.resolveProject(" in files["driver/analysis-input.nx"]
    assert "this.config.discoverCanonical(dir)" in files["driver/analysis-input.nx"], "repeated realpath"
    assert "this.input.project(file, options, true)" in files["cli/editor-cli.nx"], "repeated realpath"
    assert "this.modules.attribute(graph, 0)" in policy
    assert not re.search(r'"(editor|check|project)"', policy.split("  plan(")[1]), "request-specific entry"
    for name, code in files.items():
        if name != entry and name.startswith(("cli/", "driver/")):
            assert not re.search(r'\bnew\s+AnalysisPlan\b|(?<![=!])=\s*AnalysisEntry\.'
                                 r'|["\'](?:@?Module|\.(?:test|spec)\.nx)["\']', code), "duplicate entry"
    assert front.count("this.policy.plan(") == 1
    assert front.count("this.analysis.load(") == 1
    assert not re.search(r"\b(ModuleBuild|NativeModule|Loader)\b", front)
    assert "this.loader.load(" in files["analysis/analysis.nx"]
    assert "this.loader.application(" in files["analysis/analysis.nx"]
    # A partial graph must be positively distinguished at both ends, even
    # when the target file itself was a fully loaded re-export.
    loader = files["source/loader.nx"]
    assert "if (declarationOnly) { graph.partial(id);" in loader, "shallow declaration"
    assert "if (selected >= 0) { graph.partial(id);" in loader, "partial root"
    graph = files["source/source-graph.nx"]
    assert "if (this.complete[i] != 1) { return false; }" in graph, "full closure"
    assert "if (graph.resolved() == false) { return this.finished(1); }" in front, "partial reuse"
    before, after = front.split("if (graph.resolved() == false)")
    assert not re.search(r'\b(?:inputs|semantic|store)\s*\.\s*(?:save|publish)\s*\(', before), "partial publication"
    assert not re.search(r'\bqueries\s*\.\s*(?:save|restore)\s*\(', after), "query cache in validation"
    assert not re.search(r"\bsyntax\.(reused|parsed)\(", front), "syntax hits are not validation"
    assert "if (stop == AnalysisStop.Generate)" in front[:front.index("this.inputs.lookup(")]
    application = "this.analysis.application("
    assert front.count(application) == 2, "query and validation entry"
    assert front.index("this.policy.plan(") < front.index(application) < front.index("this.queries.query("), "query entry"
    steps = ("this.analysis.load(", "this.policy.plan(", "this.queries.query(", "graph.resolved()",
             "this.modules.check(", "this.analysis.application(", "this.semantic.open(", "result = this.analysis.check(",
             "this.effects.check(", "this.validate(", "plan.stop != AnalysisStop.Generate", "this.semantic.publish(")
    positions = [front.rindex(step) if step == application else front.index(step) for step in steps]
    assert positions == sorted(positions), "analysis order"
    for source in dependencies(files, "driver/module-check.nx"):
        assert not source.startswith(("native/", "codegen/", "cli/")), source
        assert source not in ("driver/module-build.nx", "driver/native-module.nx"), source
    js = "codegen/js/"
    pure = {js + "js-" + name + ".nx" for name in (
        "checks", "kind", "step", "live", "reachability", "symbols", "types",
        "inputs", "requirement", "plan", "selection", "view-inputs")}
    for source in dependencies(files, js + "js-checks.nx"):
        if source.startswith(("codegen/", "cli/", "driver/", "native/")):
            assert source in pure, "emitter dependency"
    checks = files[js + "js-checks.nx"]
    emitter = files[js + "js-emitter.nx"]
    assert "match (step.kind)" in emitter and "JsReachability" not in emitter, "checked operations"
    assert set(re.findall(r"text:[a-z_]+", checks)) == set(
        re.findall(r"text:[a-z_]+", files[js + "js-text.nx"])), "text coverage"
    operators = set(re.findall(r"\b(\w+);", files["ir/binary-op.nx"]))
    assert "v.binary == BinaryOp.None" in checks and operators - {"None"} == set(
        re.findall(r"op == BinaryOp\.(\w+)", files[js + "js-scalar.nx"])), "binary coverage"
    assert (front.index("this.jsChecks.check(") < front.index("this.validate(")
            < front.index("plan.stop != AnalysisStop.Generate") < front.find("if (plan.ssrSource == false)")
            < front.index("this.html.emit(") < front.index("this.js.emit(")
            < front.rindex("plan.stop != AnalysisStop.Generate") < front.index("this.desktop.emit(")), "output order"
    module = files["driver/module-check.nx"]
    assert not re.search(r"\b(ModuleBuild|NativeModule|Loader|Files|PackageStore|LlvmBackend)\b", module)
    assert "this.modules.collect(" in module
    assert (module.index("this.methods.check(") < module.index("this.limitsCheck.check(")
            < module.index(".distribution(") < module.index("output.accept("))
    writer = files["driver/module-build.nx"]
    assert not re.search(r"\b(Loader|PublicModules|SourceGraph|ModuleMethods)\b", writer)
    driver = files["driver/compiler-driver.nx"]
    assert driver.index("this.front.request(") < driver.index("if (checked.ready())") < driver.index("this.modules.write(")


if __name__ == "__main__":
    files = {str(path.relative_to(ROOT)): re.sub(r"//[^\n]*", "", path.read_text())
             for path in ROOT.rglob("*.nx") if not path.name.endswith(".test.nx")}
    check(files)
    print("single request plan and independent module publication verified")
    for name, old, new, reason in [
        ("semantic/body/class-dispatch.nx", 'let via = "$via";',
         'if (symbol == "approveShipment") { return; } let via = "$via";', "receiver name exception"),
        ("semantic/di/scope-dependencies.nx", "this.contracts.objectImports(", "this.skip(", "object dependency"),
        ("semantic/body/method-body.nx", "dispatch.begin(", 'if (name == "Security") { return -1; } dispatch.begin(',
         "receiver name exception"),
        ("codegen/js/js-types.nx", "class JsTypes", "import { JsText } from './js-text.nx'; class JsTypes",
         "emitter dependency"),
        ("codegen/js/js-checks.nx", "text:substring", "text:unknown", "text coverage"),
        ("ir/binary-op.nx", "ShiftRight;", "ShiftRight; NewOperation;", "binary coverage"),
        ("driver/front-end.nx", "if (plan.ssrSource == false)", "if (false)", "output order"),
        ("driver/analysis-policy.nx", "attr = this.modules.attribute(graph, 0);",
         'if (command != "editor") { attr = this.modules.attribute(graph, 0); }', "request-specific entry"),
        ("cli/editor-cli.nx", "let mode = args[2];",
         'if (args[1].endsWith(".test.nx")) { return 0; } let mode = args[2];', "duplicate entry"),
        ("driver/analysis-input.nx", "this.config.discoverCanonical(dir)",
         "this.config.discover(dir)", "repeated realpath"),
        ("cli/editor-cli.nx", "this.input.project(file, options, true)",
         "this.input.project(file, options, false)", "repeated realpath"),
        ("driver/front-end.nx", "if (plan.entry == AnalysisEntry.Module)",
         'if (command == "editor") { plan.entry = AnalysisEntry.Application; } '
         'if (plan.entry == AnalysisEntry.Module)', "duplicate entry"),
        ("driver/front-end.nx", "let status = this.queries.query(",
         "this.store.publish(image, graph.size(), options); let status = this.queries.query(", "partial publication"),
        ("driver/front-end.nx", "let bounds = new List<int> {};",
         "let bounds = new List<int> {}; queries.restore(key, bounds);", "query cache in validation"),
        ("driver/front-end.nx", "if (graph.resolved() == false) { return this.finished(1); }",
         "if (graph.resolved() == false) { return this.finished(0); }", "partial reuse"),
        ("driver/front-end.nx", "if (graph.resolved() == false)",
         "if (syntax.reused() > 0) { return this.finished(0); } if (graph.resolved() == false)",
         "syntax hits are not validation"),
        ("source/loader.nx", "if (declarationOnly) { graph.partial(id);",
         "if (declarationOnly) { graph.finish(id);", "shallow declaration"),
        ("source/loader.nx", "if (selected >= 0) { graph.partial(id);",
         "if (selected >= 0) { graph.finish(id);", "partial root"),
    ]:
        assert files[name].count(old) == 1
        try:
            check({**files, name: files[name].replace(old, new)})
        except AssertionError as error:
            assert str(error) == reason, (reason, error)
            print("rejected mutation:", reason)
        else:
            raise AssertionError(f"mutation survived: {reason}")
