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
    assert "this.render(g, first, end, options, positions, path)" in files[PUBLIC], "same projection"
    assert "g.confirmMember(i, member, g.methodLimit(file, member))" in files[PUBLIC], "typed item"
    assert "g.publicMember(index).inferred" in files[PUBLIC] and "g.publicMember(member).effective" in files[LIMITS], "shared member"
    assert "g.constrainMethod(use.file, use.caller, this.limit(g, i))" in files[LIMITS], "fixed point"
    assert "g.constrainMethod(" not in files[PUBLIC] and "g.call(" not in files[PUBLIC], "second inference"
    assert "checked.text()" in files[WRITER] and not re.search(r"\.render\(|\.methodLimit\(", files[WRITER]), "writer"
    return len(seen)


if __name__ == "__main__":
    files = {str(p.relative_to(ROOT)): re.sub(r"//[^\n]*", "", p.read_text())
             for p in ROOT.rglob("*.nx") if not p.name.endswith(".test.nx")}
    print("loader closure", check(files), "files")
    for name, old, new, reason in [
        ("source/availability-text.nx", "class AvailabilityText", "import { Checker } from '../semantic/checker.nx';", "reverse dependency"),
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
        (MODULE, "if (publish) {", "this.definitions.render(); if (publish) {", "single publication"),
        (PUBLIC, "g.methodLimit(file, member)", "15", "typed item"),
        (PUBLIC, "g.publicMember(index).inferred", "15", "shared member"),
        (PUBLIC, "let expected = this.render(", "let expected = this.verifyRender(", "same projection"),
        (PUBLIC, "let expected = this.render(", "g.call(0); let expected = this.render(", "second inference"),
        (LIMITS, "use.caller, this.limit(g, i)", "use.caller, 15", "fixed point"),
        (WRITER, "checked.text()", "this.render()", "writer"),
    ]:
        assert files[name].count(old) == 1, (name, old)
        try:
            check({**files, name: files[name].replace(old, new)})
        except AssertionError as error:
            assert str(error) == reason, (name, error, reason)
            print("rejected mutation", reason)
        else:
            raise AssertionError("mutation survived " + reason)
