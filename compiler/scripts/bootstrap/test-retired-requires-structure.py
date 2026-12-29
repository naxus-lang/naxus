"""Keep execution target validation and link selection independent of decorators."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src"
LOADER = "source/loader.nx"
FRONT = "driver/front-end.nx"
EFFECTS = "semantic/effects/checked-effects.nx"
SELECT = "native/linker/native-selection.nx"
AUTHOR = "driver/native-module.nx"
APP = "native/native-build.nx"


def check(files):
    for name, text in files.items():
        assert "DependencyContract" not in text and "consumeRequirements" not in text, name
        if name != LOADER:
            assert '"Requires"' not in text and "@Requires" not in text, name
    loader = files[LOADER]
    assert loader.index("graph.remember(tokens, nodes)") < loader.index("NX2620 remove @Requires") < loader.index(
        "this.modules.expose(")
    front = files[FRONT]
    assert "graph.hasMethodLimits()" in front
    assert "if (this.effects.check(graph, values, result, js) == false)" in front
    assert "this.restriction(values[n].op)" in files[EFFECTS]
    assert "NX2602 native FFI" in front and front.count("this.validate(graph,") == 2
    assert "NX2604" in files["project/module-target.nx"]
    assert "this.targets.symbol(op)" in files[SELECT]
    for feature in ("Tasks", "Threads", "Maps", "Json", "Files", "Events"):
        assert f"usage.require(NativeFeature.{feature})" in files[SELECT], feature
    for name in (AUTHOR, APP):
        assert "this.selection.collect(values, options, dependencies, usage)" in files[name], name


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    files = {p.relative_to(ROOT).as_posix(): p.read_text() for p in ROOT.rglob("*.nx")
             if not p.name.endswith(".test.nx")}
    check(files)
    for name, guard in [(FRONT, "this.effects.check"), (FRONT, "this.validate(graph,"),
                        (EFFECTS, "this.restriction"), (SELECT, "this.targets.symbol"),
                        (SELECT, "usage.require(NativeFeature.Tasks)"),
                        (AUTHOR, "this.selection.collect"), (APP, "this.selection.collect")]:
        try:
            check({**files, name: files[name].replace(guard, "", 1)})
        except AssertionError:
            continue
        raise AssertionError((name, guard))
    print("target checks and selected native requirements preserved, seven mutations rejected")
