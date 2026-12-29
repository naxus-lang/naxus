"""Check the direction of package dependencies, including negative controls."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[3]
IMPORT = re.compile(r"""\bfrom\s+['"]([^'"]+)['"]""")
IR = re.compile(r"""\bCheckedValue\b|\.\s*op\b|['"]library:""")
RECEIPT = re.compile(r"""['"](?:dependency (?:link|check) |naxus-native-v|(?:list|map|json)-1)|\.linkEdges\(""")
NATIVE = "compiler/src/native/native-build.nx"
MODULE = "compiler/src/driver/native-module.nx"
LINKER = "compiler/src/native/linker/clang-linker.nx"
JS = "compiler/src/codegen/js/js-build.nx"


def violations(path, source):
    if path.startswith(("tooling/", "tools/pm/")):
        if IR.search(source):
            yield "compiler instruction"
        if re.search(r"""['"]workspace:compiler['"]""", source):
            yield "compiler dependency"
        for spec in IMPORT.findall(source):
            package = "tooling" if path.startswith("tooling/") else "tools/pm"
            if spec.startswith("."):
                if not (ROOT / path).parent.joinpath(spec).resolve().is_relative_to(ROOT / package):
                    yield "outside package"
            elif not (spec.startswith("@naxus/") or (package == "tools/pm" and spec == "tooling")):
                yield "reverse import"
        if path.startswith("tools/pm/") and RECEIPT.search(source):
            yield "PM receipt interpretation"
    if path in (NATIVE, MODULE, LINKER, JS):
        if RECEIPT.search(source) or re.search(r"""['"](?:compiled/|/receipt/|/unit/|/recorded-link/)""", source):
            yield "raw package data"
        if "List<ResolvedDependency>" not in source or "List<ResolvedEdge>" not in source:
            yield "untyped handoff"
    if path == NATIVE:
        order = [source.find(call) for call in (".snapshot(", ".compatibleSdk(", ".linker.inputs(")]
        if min(order) < 0 or order != sorted(order):
            yield "SDK before selection"
    if path == JS and (".checked(" not in source or "ClangLinker" in source or ".nxi.o" in source):
        yield "JS resolution"


sources = {path: (ROOT / path).read_text() for path in (NATIVE, MODULE, LINKER, JS)}
for package in ("tooling", "tools/pm"):
    for file in [ROOT / package / "naxus.toml", *(ROOT / package / "src").rglob("*.nx")]:
        sources[file.relative_to(ROOT).as_posix()] = file.read_text()
errors = [(path, reason) for path, source in sources.items() for reason in violations(path, source)]
assert not errors, errors
print(f"checked {len(sources)} package, PM and generator files")

# Inject changes in memory. A passing repository scan alone does not prove
# that either a manifest dependency or a new instruction reader is caught.
pm = "tools/pm/src/package-cli.nx"
for path, change, expected in [
    ("tools/pm/naxus.toml", 'alias = "workspace:compiler"', "compiler dependency"),
    (pm, "import { Engine } from 'compiler';", "reverse import"),
    ("tooling/src/main.nx", "import { Engine } from '../../compiler/src/main.nx';", "outside package"),
    (pm, 'if (values[i].op.startsWith("library:")) {}', "compiler instruction"),
    ("tooling/src/project/package-graph.nx", "let items = new List<CheckedValue> {};", "compiler instruction"),
    (pm, 'let row = "dependency link ";', "PM receipt interpretation"),
    (LINKER, 'let receipt = this.store.linkEdges(api);', "raw package data"),
    (JS, 'let objectPath = item.definition + ".nxi.o";', "JS resolution"),
]:
    assert expected in violations(path, sources[path] + "\n" + change), (path, expected)
    print("rejected", path, expected)
for path, name, expected in [(NATIVE, ".compatibleSdk(", "SDK before selection"),
                             (JS, ".checked(", "JS resolution"),
                             (MODULE, "List<ResolvedEdge>", "untyped handoff")]:
    assert expected in violations(path, sources[path].replace(name, "removed")), (path, expected)
    print("rejected omission", path, name)
