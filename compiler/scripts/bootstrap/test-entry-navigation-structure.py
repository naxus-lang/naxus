"""Check that narrowing preserves entry resolution and never authorizes validation."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2] / "src"
FRONT = "driver/front-end"
INPUT = "driver/analysis-input"
SOURCE = "source/editor-source"
LOADER = "source/loader"
RESOLVE = "source/availability"
QUERY = "analysis/reference-query"


def check(files):
    hints = files[INPUT].split("  query(")[1]
    assert 'if (stop == AnalysisStop.Query)' in hints and (
        hints.index("if (stop == AnalysisStop.Query)") < hints.index('options.add("inspect/')), "query only"
    loader = files[LOADER]
    source = files[SOURCE]
    assert "this.editor.entryImport(" in loader and "visit = selected == i;" not in loader, "entry closure"
    assert "NodeKind.Decorator" in source and "NodeKind.Atom" in source, "entry references"
    assert "this.binds(" in source.split("  entryImport(")[1].split("\n  }")[0], "entry binding"
    assert "this.local(" in source.split("  binds(")[1].split("\n  }")[0], "local alias"
    assert "this.editor.receiverImport(" in loader, "receiver closure"
    assert "g.standard(file, name, base)" in files[RESOLVE], "resolved owner"
    assert "this.availability.injected(graph, 0," in loader, "injection"
    assert "this.availability.application(" not in files[QUERY], "second entry selection"
    front = files[FRONT]
    tail = front.split("if (plan.stop == AnalysisStop.Query) {")[1]
    query, _, validation = tail.partition("if (graph.resolved() == false) { return this.finished(1); }")
    assert validation and "this.semantic.publish(" in validation, "partial reuse"
    for code in (source, files[QUERY], loader, hints, query):
        assert not re.search(r'"(?:Web|Desktop|Api)Application"', code), "duplicate name policy"
    apply = "if (this.analysis.application(graph, packages) == false) { return this.finished(1); }"
    assert apply in query and apply in validation, "shared entry"
    assert query.index("plan.entry == AnalysisEntry.Application") < query.index(apply) < query.index(
        "this.modules.complete(") < query.index("this.queries.query("), "entry before result"
    assert "this.semantic." not in query and ".emit(" not in query, "query stop"


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    files = {name: re.sub(r"//[^\n]*", "", (ROOT / (name + ".nx")).read_text())
             for name in (FRONT, INPUT, SOURCE, LOADER, RESOLVE, QUERY)}
    check(files)
    for name, old, new, label in [
        (INPUT, "if (stop == AnalysisStop.Query)", "if (true)", "query only"),
        (LOADER, "this.editor.entryImport(", "ignored(", "entry closure"),
        (SOURCE, "NodeKind.Decorator", "NodeKind.Method", "entry references"),
        (SOURCE, "this.binds(", "ignored(", "entry binding"),
        (LOADER, "this.editor.receiverImport(", "ignored(", "receiver closure"),
        (SOURCE, "this.local(", "original(", "local alias"),
        (SOURCE, "class EditorSource", 'class EditorSource { "ApiApplication"', "duplicate name policy"),
        (RESOLVE, "g.standard(file, name, base)", "name", "resolved owner"),
        (LOADER, "this.availability.injected(graph, 0,", "ignored(", "injection"),
        (QUERY, "class ReferenceQuery", "class ReferenceQuery { this.availability.application(", "second entry selection"),
        (FRONT, "this.analysis.application(graph, packages)", "true", "shared entry"),
        (FRONT, "if (graph.resolved() == false)", "if (false)", "partial reuse"),
        (FRONT, "let status = this.queries.query(", "this.semantic.publish(); let status = this.queries.query(", "query stop"),
    ]:
        assert old in files[name], old
        try:
            check({**files, name: files[name].replace(old, new, 1 if name == FRONT else -1)})
        except AssertionError as error:
            assert str(error) == label, (label, error)
            print("rejected mutation", label)
        else:
            raise AssertionError("mutation survived " + label)
