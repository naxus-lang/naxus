"""Check that both clients use freshly bound, verified definition locations."""
from pathlib import Path
import re
import runpy

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1] / "src"
LSP = HERE.parents[2] / "tools/lsp/src/server"
dependencies = runpy.run_path(str(HERE / "test-analysis-structure.py"))["dependencies"]
FRONT = "driver/front-end.nx"
CHECK = "driver/module-check.nx"
CACHE = "driver/query-cache.nx"
KEY = "driver/source-fingerprint.nx"
EDITOR = "analysis/editor.nx"
PUBLIC = "source/public-definition.nx"
LOADER = "source/loader.nx"


def check(files):
    for name in dependencies(files, LOADER):
        assert not name.startswith(("semantic/", "codegen/", "driver/", "analysis/", "native/")), "reverse edge"
        assert name != PUBLIC, "early verification"
    front = files[FRONT]
    query = front.split("if (plan.stop == AnalysisStop.Query) {")[1].split("let status = this.queries.query(")[0]
    assert front.count("queries.restore(") == front.count("queries.save(") == 1, "query scope"
    assert query.index("if (workspace)") < query.index("if (syntax.full() == false)") < query.index(
        "this.fingerprint.inspection(graph, packages, options)") < query.index("queries.restore(identity, prior)") < query.index(
        "this.modules.complete(") < query.index("queries.save(identity, graph)"), "current input"
    module = files[CHECK]
    assert 'if (mode != "inspect")' in module and 'if (graph.loaded(0))' in module, "partial only"
    assert 'this.imports.owner(graph.path(entry), options).startsWith("#")' in module, "workspace only"
    assert module.index("if (prior.length() == 0)") < module.index("this.methods.complete(") < module.index(
        "this.limitsCheck.check(") < module.index("this.definitions.freeze(graph, prior)") < module.index(
        "this.definitions.verify("), "shared verification"
    assert "if (identity != this.key)" in files[CACHE] and "if (graph.errorCount() > 0)" in files[CACHE], "valid bounds"
    assert not re.search(r"\b(MemberLocation|ImportEdge|Diagnostic|CheckedValue|ResolvedCall)\b|\.offset\b", files[CACHE]), "retained target"
    key = files[KEY]
    assert "this.fingerprint(graph, key, records)" in key and "graph.source(j)" in key and "paths[edge.target]" in key, "dependency closure"
    definition = files[PUBLIC].split("  verify(")[1].split("  signatures(")[0]
    assert definition.index("this.files.readText(path)") < definition.index("if (this.project(") < definition.index(
        "g.locatePublication(") < definition.index("DefinitionStatus.Matched"), "current interface"
    editor = files[EDITOR].split("  symbol(")[1].split("  members(")[0]
    assert "path = edge.definition;" in editor and "offset = edge.offset;" in editor and "g.memberOffset(f, index, binding)" in editor, "bound offsets"
    for name in (EDITOR, "analysis/reference-query.nx", "navigation.rs", "shared.rs"):
        assert not re.search(r"\b(ApplicationLimits|PublicDefinition|TypeGuarantees)\b|[.]nxi\b|[.](methodLimit|constrainMethod|modified)\(", files[name]), "duplicate policy"
    assert "shared::query(" in files["navigation.rs"] and "encode_utf16()" in files["navigation.rs"], "transport"


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    files = {str(p.relative_to(ROOT)): re.sub(r"//[^\n]*", "", p.read_text())
             for p in ROOT.rglob("*.nx") if not p.name.endswith(".test.nx")}
    for name in ("navigation.rs", "shared.rs"):
        files[name] = (LSP / name).read_text()
    check(files)
    for name, original, change, expected in [
        (LOADER, "class Loader", "import { Checker } from '../semantic/checker.nx';", "reverse edge"),
        (FRONT, "queries.save(identity, graph);", "discard();", "query scope"),
        (CHECK, 'if (graph.loaded(0))', 'if (false)', "partial only"),
        (CHECK, 'startsWith("#")', 'startsWith("")', "workspace only"),
        (CACHE, "identity != this.key", "false", "valid bounds"),
        (CACHE, "graph.errorCount() > 0", "false", "valid bounds"),
        (CACHE, "private count: int;", "private target: MemberLocation;", "retained target"),
        (KEY, "graph.source(j)", "graph.path(j)", "dependency closure"),
        (KEY, "paths[edge.target]", "paths[j]", "dependency closure"),
        (EDITOR, "offset = edge.offset;", "offset = 0;", "bound offsets"),
        (EDITOR, "path = edge.definition;", 'path = "local.nxi";', "bound offsets"),
        (EDITOR, "class Editor", "class Editor { g.methodLimit(0, 0);", "duplicate policy"),
        ("navigation.rs", "let start = Position::new(line, col);", "file.modified();", "duplicate policy"),
        ("navigation.rs", "encode_utf16()", "chars()", "transport"),
    ]:
        assert files[name].count(original) == 1, original
        try:
            check({**files, name: files[name].replace(original, change)})
        except AssertionError as error:
            assert str(error) == expected, (error, expected)
            print("rejected mutation", expected)
        else:
            raise AssertionError("mutation survived " + original)
