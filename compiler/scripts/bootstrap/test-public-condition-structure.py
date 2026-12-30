"""Reject early verification, duplicate inference and loss of selected route information."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2] / "src"
LOADER = "source/loader.nx"
PUBLIC = "source/public-definition.nx"
GRAPH = "source/source-graph.nx"
ROUTES = "source/public-modules.nx"
NATIVE = "source/native-interface.nx"
FRONT = "driver/front-end.nx"
MODULE = "driver/module-check.nx"
WRITER = "driver/module-build.nx"
BODIES = "semantic/body/module-methods.nx"
LIMITS = "semantic/effects/application-limits.nx"
GUARANTEES = "semantic/effects/type-guarantees.nx"


def check(files):
    pending, seen = [LOADER], set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        assert not name.startswith(("semantic/", "analysis/", "codegen/", "native/", "driver/", "cli/")), "reverse dependency"
        assert name != PUBLIC, "early verification"
        for path in re.findall(r"""from\s*['"]([.][^'"]+)['"]""", files[name]):
            pending.append(str(((ROOT / name).parent / path).resolve().relative_to(ROOT)))
    assert not re.search(r"\.(verify|verified|render|methodLimit|constrainMethod)\(", files[LOADER]), "loader inference"
    direct = files[GRAPH].split("  directUse(")[1].split("  recordCall(")[0]
    assert "constrainMethod" not in direct and "this.calls.add(" in direct, "premature direct limit"
    assert "this.modules.expose(" in files[LOADER] and "this.modules.expose(" in files[MODULE], "shared routes"
    assert "declared = original.declared" in files[ROUTES] and "inherited & original.inherited" in files[ROUTES], "origin"
    assert "available: 15, file: file, name: symbol" in files[NATIVE], "native route leakage"
    assert "effective: route.available & inferred" in files[GRAPH], "effective condition"
    assert "g.checkedBody(file) == false" in files[BODIES] and "g.loaded(route.entry) == false" in files[BODIES], "coverage"
    assert "scratch, -1, true, packages" in files[BODIES], "unreachable receiver"
    front = files[FRONT]
    assert front.count("this.modules.complete(") == 2, "shared requests"
    assert front.index("this.modules.complete(") < front.index("this.queries.query("), "query"
    assert front.index("result = this.analysis.check(") < front.rindex("this.modules.complete(") < front.index("this.effects.check("), "application"
    module = files[MODULE]
    author, common = module.split("  complete(")
    assert author.index("this.methods.check(") < author.index("this.complete(") < author.index("this.definitions.render("), "author"
    assert common.index("this.methods.complete(") < common.index("this.limitsCheck.check(") < common.index(
        "this.definitions.freeze(") < common.index("this.definitions.verify(") < common.index("this.limitsCheck.diagnose("), "order"
    assert module.count("this.definitions.render(") == 1 and common.count("this.limitsCheck.check(") == 1, "single publication"
    assert author.index("this.complete(") < author.index("this.definitions.valid(") < author.find("if (publish)") < author.index("this.definitions.render("), "build only"
    assert 'this.project(g, first, end, options, positions, path, cursor)' in files[PUBLIC] and (
        'this.project(g, first, end, options, positions, "", cursor)' in files[PUBLIC]), "same projection"
    assert "g.confirmMember(i, member, g.methodLimit(file, member))" in files[PUBLIC], "typed item"
    assert "g.publicMember(index).inferred" in files[PUBLIC] and "g.publicMember(member).effective" in files[LIMITS], "shared member"
    assert "g.constrainMethod(use.file, use.caller, this.limit(g, i))" in files[LIMITS], "fixed point"
    assert "g.constrainMethod(" not in files[PUBLIC] and "g.call(" not in files[PUBLIC], "second inference"
    assert "checked.text()" in files[WRITER] and not re.search(r"\.render\(|\.methodLimit\(", files[WRITER]), "writer"
    assert common.index("this.definitions.freeze(") < common.find(
        "if (this.guarantees.check(graph, masks) == false)") < common.index("this.definitions.verify("), "author gate"
    assert "if (masks[file] != 0) { promise = allowed; }" in files[ROUTES], "explicit all"
    assert "if (declared != 0) { promised = declared; }" in files[ROUTES], "explicit type"
    assert "inherited & original.available" in files[ROUTES], "re-export"
    assert "g.directUse(file, -1, typeNode, k)" in files["source/availability.nx"], "constructor"
    assert "masks[edge.target] != 0" in files[BODIES], "private completion"
    assert "if (use.method < 0) { return g.edge(use.binding).available; }" in files[LIMITS], "direct use"
    assert "allowed = allowed & g.edge(use.binding).available" in files[LIMITS], "selected route"
    for phrase in ("let support = route.inferred;", "support = support & item.inferred;",
                   "let promised = route.promised;", "(promised & support) != promised",
                   "(route.declared & route.inherited) != route.declared", "if (route.available == 0)",
                   "let declared = masks[use.file];", "(declared & supported) != declared"):
        assert phrase in files[GUARANTEES], "guarantee " + phrase
    assert not re.search(r"\b(CheckedValue|PublicDefinition|ModuleBuild|Files|Host)\b|constrainMethod\(", files[GUARANTEES]), "independent validation"
    return len(seen)


if __name__ == "__main__":
    files = {str(p.relative_to(ROOT)): re.sub(r"//[^\n]*", "", p.read_text())
             for p in ROOT.rglob("*.nx") if not p.name.endswith(".test.nx")}
    print("loader closure", check(files), "files")
    for name, old, new, reason in [
        ("source/availability-text.nx", "class AvailabilityText", "import { Checker } from '../semantic/checker.nx';", "reverse dependency"),
        ("project/package-syntax.nx", "./output-receipt.nx", "../driver/output-files.nx", "reverse dependency"),
        (LOADER, "class Loader", "import { PublicDefinition } from './public-definition.nx';", "early verification"),
        (LOADER, "this.modules.expose(", "this.definitions.verify(", "loader inference"),
        (GRAPH, "this.directLimits = 1;", "this.constrainMethod(file, caller, 8);", "premature direct limit"),
        (GRAPH, "route.available & inferred", "inferred", "effective condition"),
        (ROUTES, "inherited & original.inherited", "inherited", "origin"),
        (NATIVE, "available: 15, file: file, name: symbol", "available: mask, file: file, name: symbol", "native route leakage"),
        (BODIES, "g.checkedBody(file) == false", "true", "coverage"),
        (BODIES, "g.loaded(route.entry) == false", "false", "coverage"),
        (FRONT, "this.modules.complete(graph, packages, options, temporary", "other(graph, packages, options, temporary", "shared requests"),
        (MODULE, "this.limitsCheck.check(graph);", "this.definitions.verify(); this.limitsCheck.check(graph);", "order"),
        (MODULE, "      output.accept(", "      this.definitions.render(); output.accept(", "single publication"),
        (PUBLIC, "g.methodLimit(file, member)", "15", "typed item"),
        (PUBLIC, "g.publicMember(index).inferred", "15", "shared member"),
        (PUBLIC, "positions, path, cursor)", "positions, path, other)", "same projection"),
        (MODULE, "if (publish) {\n      text =", "if (true) {\n      text =", "build only"),
        (PUBLIC, "if (this.project(g, first, end, options, positions, path,", "g.call(0); if (this.project(g, first, end, options, positions, path,", "second inference"),
        (LIMITS, "use.caller, this.limit(g, i)", "use.caller, 15", "fixed point"),
        (WRITER, "checked.text()", "this.render()", "writer"),
        (MODULE, "if (this.guarantees.check(graph, masks) == false)", "if (false)", "author gate"),
        (ROUTES, "promise = allowed;", "promise = 0;", "explicit all"),
        (ROUTES, "promised = declared;", "promised = parents[i];", "explicit type"),
        (ROUTES, "inherited & original.available", "inherited", "re-export"),
        ("source/availability.nx", "g.directUse(file, -1, typeNode, k)", "true", "constructor"),
        (BODIES, "masks[edge.target] != 0", "false", "private completion"),
        (LIMITS, "if (use.method < 0)", "if (false)", "direct use"),
        (LIMITS, "allowed = allowed & g.edge(use.binding).available", "allowed = allowed", "selected route"),
        *[(GUARANTEES, phrase, change, "guarantee " + phrase) for phrase, change in [
            ("let support = route.inferred;", "let support = 15;"),
            ("support = support & item.inferred;", "support = item.inferred;"),
            ("let promised = route.promised;", "let promised = route.available;"),
            ("(promised & support) != promised", "(promised & support) == 0"),
            ("(route.declared & route.inherited) != route.declared", "false"),
            ("if (route.available == 0)", "if (false)"),
            ("let declared = masks[use.file];", "let declared = 0;"),
            ("(declared & supported) != declared", "false"),
        ]],
    ]:
        assert files[name].count(old) == 1, (name, old)
        try:
            check({**files, name: files[name].replace(old, new)})
        except AssertionError as error:
            assert str(error) == reason, (name, error, reason)
            print("rejected mutation", reason)
        else:
            raise AssertionError("mutation survived " + reason)
