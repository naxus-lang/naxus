"""Check the declaration handoff and prove that broken variants are detected."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2] / "src"
GRAPH = "source/source-graph.nx"
SELECT = "semantic/body/calls/method-invocation.nx"
BODY = "semantic/body/body-analysis.nx"
LIMITS = "semantic/effects/application-limits.nx"
EDITOR = "analysis/editor.nx"
QUERY = "analysis/reference-query.nx"
HINTS = "analysis/member-hints.nx"
CACHE = "semantic/body/scalar-bodies.nx"
PUBLIC = "source/public-definition.nx"
NATIVE = "source/native-interface.nx"


def check(files):
    graph = files[GRAPH]
    point = graph.split("  resolveCall(")[1].split("  restoreCalls(")[0]
    for key in ("file", "caller", "site", "receiver", "method"):
        assert re.search(rf"\b{key}: {key}\b", point), f"identity {key}"
    assert "binding: this.callRoute(file, site, receiver)" in point, "route"
    assert "this.nodeAt(ref.file, ref.site).token" in graph, "source token"
    selection = files[SELECT].split("  resolve(")[1]
    assert "method: members[result + 1].position" in selection, "overload"
    assert selection.index("selections.add(") < selection.index("ops.emit("), "before lowering"
    assert "members[result].name" in selection, "instruction signature"
    assert "graph.recordCall(file, caller, selected.site, receiver, selected.method)" in files[BODY], "publication"
    assert "graph.recordCall(origin, caller, site, receiver, selected)" in files["semantic/checker.nx"], "fold"
    assert "g.recordCall(" in files["semantic/application/projection.nx"], "projection"
    assert "graph.recordCall(file, use.caller, use.site, use.receiver, use.method)" in files["semantic/body/service-template.nx"], "shared receiver"
    limits = files[LIMITS]
    assert "g.methodLimit(file, use.method)" in limits and "g.callToken(i).start" in limits, "diagnostic"
    assert "end = g.callToken(i).end;" in limits and "end: end" in limits, "diagnostic end"
    assert not re.search(r"\b(CheckedValue|CallTarget|NodeKind|declarationRoot|indexOf)\b|wordAt\(0,", limits), "diagnostic lookup"
    assert "g.methodLimit(file, member)" in files[PUBLIC], "public limit"
    assert "g.memberLocation(file, ids[j]" in files[PUBLIC], "source mirror"
    assert "g.memberLocation(file, nodes[p].right" in files[NATIVE], "native span"
    editor = files[EDITOR]
    symbol = editor.split("  symbol(")[1].split("  members(")[0]
    assert "g.memberOffset(f, index, binding)" in symbol, "declaration offset"
    assert not re.search(r"\b(readText|indexOf|find|members|named)\(", symbol), "editor lookup"
    chosen = editor.split("if (selected >= 0) {")[1].split("return 0;")[0]
    assert 'this.symbol(g, fileId, use.method, "method", "", use.binding)' in chosen, "definition and hover"
    assert not re.search(r"\b(find|members|named|candidates|wordAt|indexOf)\(", chosen), "selected lookup"
    selected = files[QUERY].split("  selected(")[1].split("  candidates(")[0]
    assert "g.nodeAt(file, use.site).token == token" in selected, "query token"
    assert not re.search(r"\b(find|members|named|candidates|indexOf)\(", selected), "query lookup"
    assert "this.references.candidates(" in editor and "candidates.length() > 1" in editor, "candidates"
    assert "g.constructorBinding(f, base)" in editor and (
        "return this.members(g, g.edge(binding).target, key, false, binding)" in editor
    ), "candidate route"
    assert "this.constructorBinding(file, this.wordAt(file, target))" in graph, "alias binding"
    assert "this.references.recorded(g, f, value.token)" in files[HINTS] and (
        "choices.length() != 1" in files[HINTS] and ".decl.find(" not in files[HINTS]
    ), "return type"
    assert "if (location.node == node)" in graph and "location.section == section" in graph and (
        "location.path == this.edges[binding].definition" in graph
    ), "section identity"
    assert "if (cursor.complete() == false) { return false; }" in files[PUBLIC] and (
        files[PUBLIC].index("cursor.complete()") < files[PUBLIC].index("g.locateMembers(pending)")
    ), "atomic projection"
    assert files[NATIVE].count("this.bindMembers(g, text, pending)") == 2 and (
        "text.substring(item.offset, item.end) != g.wordAt(item.file, item.node)" in files[NATIVE]
    ), "native name range"
    for entry in ("goto_definition", "hover"):
        handler = files["server.rs"].split(f"async fn {entry}(")[1].split("async fn ")[0]
        assert "Query::Inspect" in handler and ".symbols" in handler, "shared inspect"
    cache = files[CACHE]
    for text in ("callee != fields[selected].position", "g.tokenAt(file, node.token).start",
                 "g.tokenAt(target, g.nodeAt(target, callee).token).start", "site <= lastSite",
                 "g.wordAt(target, callee) != fields[selected].name",
                 "g.resolveCall(file, caller, site, declaration, callee)", "g.restoreCalls(pending)"):
        assert text in cache, "restore " + text
    assert cache.index("g.restoreCalls(pending)") > cache.rindex("return false;"), "atomic restore"
    value = files["ir/checked-value.nx"].split("struct CheckedValue")[1].split("}")[0]
    assert set(re.findall(r"(\w+):", value)) == {"binary", "typeName", "op", "left", "right"}, "per-value metadata"
    pending = [EDITOR, LIMITS]
    seen = set()
    while pending:
        f = pending.pop()
        if f not in seen:
            seen.add(f)
            assert not f.startswith(("codegen/", "native/", "cli/")), "backend dependency"
            for path in re.findall(r"""from\s+['"]([.][^'"]+)['"]""", files[f]):
                pending.append(str(((ROOT / f).parent / path).resolve().relative_to(ROOT)))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    files = {str(p.relative_to(ROOT)): re.sub(r"//[^\n]*", "", p.read_text())
             for p in ROOT.rglob("*.nx") if not p.name.endswith(".test.nx")}
    files["server.rs"] = (ROOT.parents[1] / "tools/lsp/src/server.rs").read_text()
    check(files)
    for path, old, new, reason in [
        (GRAPH, "site: site,\n      receiver: receiver", "site: 0,\n      receiver: receiver", "identity site"),
        (GRAPH, "receiver: receiver, method: method", "receiver: 0, method: method", "identity receiver"),
        (GRAPH, "binding: this.callRoute(file, site, receiver)", "binding: -1", "route"),
        (SELECT, "members[result + 1].position });", "members[method].position });", "overload"),
        (LIMITS, "start = g.callToken(i).start;", "g.wordAt(0, i); start = g.callToken(i).start;", "diagnostic lookup"),
        (LIMITS, "end = g.callToken(i).end;", "end = start + 1;", "diagnostic end"),
        (EDITOR, "offset = g.memberOffset", "this.files.readText(path).indexOf(name); offset = g.memberOffset", "editor lookup"),
        (EDITOR, "let use = g.call(selected);", "let use = g.call(selected); g.named(key);", "selected lookup"),
        (EDITOR, "g.constructorBinding(f, base)", "g.firstImport(f)", "candidate route"),
        (GRAPH, "this.constructorBinding(file, this.wordAt(file, target))", "first", "alias binding"),
        (HINTS, "this.references.recorded(g, f, value.token)", "this.decl.find(g, f, index, name)", "return type"),
        (GRAPH, "location.section == section", "true", "section identity"),
        (PUBLIC, "if (cursor.complete() == false) { return false; }", "", "atomic projection"),
        (NATIVE, "text.substring(item.offset, item.end)", "signature", "native name range"),
        ("server.rs", "let values: Vec<_> = a\n            .symbols", "let values = get_hints()", "shared inspect"),
        (NATIVE, "g.memberLocation(file, nodes[p].right,", "g.memberLocation(file, 0,", "native span"),
        (CACHE, "site <= lastSite", "site < 0", "restore site <= lastSite"),
        (CACHE, "g.restoreCalls(pending);", "", "restore g.restoreCalls(pending)"),
        (CACHE, "g.wordAt(target, callee) != fields[selected].name", "false",
         "restore g.wordAt(target, callee) != fields[selected].name"),
        (QUERY, "class ReferenceQuery", "import { JsEmitter } from '../codegen/js/js-emitter.nx';\nclass ReferenceQuery", "backend dependency"),
    ]:
        assert files[path].count(old) == 1, old
        try:
            check({**files, path: files[path].replace(old, new)})
        except AssertionError as e:
            assert str(e) == reason, (e, reason)
            print("rejected mutation:", reason)
        else:
            raise AssertionError("mutation survived: " + reason)
