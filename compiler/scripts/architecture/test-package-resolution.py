"""Check the direction of package dependencies, including negative controls."""
from pathlib import Path
import re

from publication_paths import check_publication_paths

ROOT = Path(__file__).resolve().parents[3]
IMPORT = re.compile(r"""\bfrom\s+['"]([^'"]+)['"]""")
IR = re.compile(r"""\bCheckedValue\b|\.\s*op\b|['"]library:""")
RECEIPT = re.compile(r"""['"](?:dependency (?:link|check) |naxus-native-v|(?:list|map|json)-1)|\.linkEdges\(""")
NATIVE = "compiler/src/native/native-build.nx"
MODULE = "compiler/src/driver/native-module.nx"
LINKER = "compiler/src/native/linker/clang-linker.nx"
JS_DIR = "compiler/src/codegen/js/"
JS = JS_DIR + "js-checks.nx"
JS_SELECTION = JS_DIR + "js-selection.nx"
JS_EMIT = JS_DIR + "js-emitter.nx"
JS_INPUTS = JS_DIR + "js-inputs.nx"
JS_BUILD = JS_DIR + "js-build.nx"
PLAN = "compiler/src/native/linker/native-plan.nx"
SELECT = "compiler/src/native/linker/native-selection.nx"
REACH = "compiler/src/native/linker/native-reachability.nx"
RUNTIME = "compiler/src/native/sdk/sdk-inputs.nx"
LIBRARIES = "compiler/src/native/sdk/sdk-libraries.nx"
PROVIDER = "compiler/src/native/sdk/sdk-provider.nx"
PROJECT = "compiler/src/driver/project-build.nx"
CACHE = "compiler/src/driver/native-cache.nx"
DRIVER = "compiler/src/driver/compiler-driver.nx"
NATIVE_FILES = (NATIVE, MODULE, LINKER, PLAN, SELECT, REACH, RUNTIME, PROJECT, CACHE, DRIVER)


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
    if path.startswith(("compiler/src/driver/", "compiler/src/native/", JS_DIR)):
        if RECEIPT.search(source) or re.search(r"""['"](?:compiled/|/receipt/|/unit/|/recorded-link/)""", source):
            yield "raw package data"
    if path in (NATIVE, MODULE, SELECT, JS, JS_SELECTION):
        if "List<ResolvedDependency>" not in source or "List<ResolvedEdge>" not in source:
            yield "untyped handoff"
    if path in (NATIVE, MODULE):
        if (source.count(".selection.collect(") != 1 or source.count(".snapshot(") != 1 or
                source.count("new NativeUsage") != 1):
            yield "extract once"
    if path == NATIVE:
        order = [source.find(call) for call in (".snapshot(", ".compatibleSdk(", ".selection.collect(",
                                                 ".selection.objects(", ".runtime.select(")]
        if min(order) < 0 or order != sorted(order):
            yield "SDK before selection"
    if path == MODULE:
        order = [source.find(call) for call in (".snapshot(", ".selection.collect(", ".store.buildInputs(")]
        if min(order) < 0 or order != sorted(order) or ".reachability.prune(values, exports)" not in source:
            yield "module roots"
    if path == SELECT:
        if source.count("this.targets.symbol(op)") != 1 or "this.store.receiver(item.name, item.unit)" not in source:
            yield "selected receiver"
        if "edge.recordedLink" not in source or "units[u] == item.unit" not in source:
            yield "object closure"
    if path in (LINKER, CACHE, RUNTIME, PLAN) or path.startswith("compiler/src/native/sdk/"):
        if IR.search(source) or re.search(r"Resolved(?:Dependency|Edge)|CallTarget|PackageStore", source):
            yield "reinterpreted input"
    if path in (LINKER, CACHE, RUNTIME):
        if "plan: NativePlan" not in source:
            yield "untyped plan"
    if path in (LINKER, CACHE) and re.search(r"Sdk(?:Inputs|Provider|Libraries)|NativeUsage|NativeSelection|naxus_libraries\.txt", source):
        yield "late SDK selection"
    if path == LINKER and ("item.search" not in source or 'args.add("-l" + item.value)' not in source or "link(sdk:" in source):
        yield "unresolved library"
    if path in (PROVIDER, NATIVE, RUNTIME, LIBRARIES) and re.search(r'"-l(?:\w+)?"', source):
        yield "premature linker argument"
    if path == LIBRARIES:
        if source.count(".readText(") != 1 or "plan.search(" not in source:
            yield "library resolution"
    if path == RUNTIME and (source.count(".provider.select(") != 1 or
                            ".provider.select(root, contracts, plan)" not in source):
        yield "separate provider closures"
    if path == NATIVE:
        if source.count(".libraries.resolve(") != 1 or ".libraries.resolve(" in source.split("  linked(")[-1]:
            yield "unresolved library"
    if path == PROJECT:
        if (source.count(".native.inputs(") != 1 or
                not all(re.search(r"\." + call + r"\([^;]+, plan\)", source)
                        for call in ("inputs", "fingerprint", "linked"))):
            yield "shared plan"
    if path == DRIVER and source.index(".reachability.prepare(") > source.index(".projects.build("):
        yield "late reachability"
    if path.startswith(("compiler/src/driver/", "compiler/src/native/")):
        if path not in (NATIVE, MODULE, SELECT) and re.search(r"\b(?:import\s*\{[^}]*NativeSelection|new\s+NativeUsage)\b", source):
            yield "extra extraction path"
        if path not in (REACH, SELECT) and (re.search(r"""['"](?:library:|link-source:|invoke:|borrow:)""", source)
                                            or "targets.symbol(" in source):
            yield "duplicate instruction reader"
    if path.startswith(JS_DIR):
        if path not in (JS, JS_SELECTION) and re.search(r"\bJsSelection\b|\.selection\s*\.\s*(?:collect|declarations)\s*\(", source):
            yield "JS repeated extraction"
        if path in (JS_BUILD, JS_EMIT) and re.search(r"\blinks\s*\.\s*(?:need|accept|select)\s*\(|\bJsInputs\b", source):
            yield "JS plan recomputed"
        if re.search(r"ClangLinker|NativePlan|NativeSelection|\.nxi\.o|\.needs(?:List|Map|Json)|/native-library/", source):
            yield "JS resolution"
        if path != JS_INPUTS and re.search(r"\.readText\(|/runtime/js/|\.mjs[\x22\x27]", source):
            if path != JS_BUILD or ".readText(" in source or "/runtime/js/" in source:
                yield "JS SDK input outside selection"
        if path == JS:
            order = [source.find(call) for call in (".snapshots.checked(", ".reach.analyze(",
                     ".selection.declarations(", "if (live.has(i))", ".selection.collect(", ".inputs.load(")]
            if min(order) < 0 or sorted(order) != order or source.count(".selection.collect(") != 1:
                yield "JS resolution"
        if path == JS_SELECTION:
            if "options" in source or "PackageImports" in source:
                yield "JS reinterpreted package"
            for fact in ("live.has(i)", "graph.named(name)", "path.startsWith(base", "item.name", "edge.target == name",
                         "edge.recordedLink == false", 'item.unit != ""'):
                if fact not in source:
                    yield "JS source selection"
        if path in (JS_BUILD, JS_EMIT, JS_INPUTS) and re.search(r"ResolvedDependency|ResolvedEdge|DependencySnapshot", source):
            yield "JS reinterpreted package"
        if path == JS_EMIT and ("links: JsPlan" not in source or "links.source(j)" not in source):
            yield "JS unchecked output"
        if path == JS_INPUTS and not all(part in source for part in
                ('"links.txt"', 'this.expand(', 'j < links.count()', 'links.need(targets[k], item.site)')):
            yield "JS SDK closure"
        if any(name in source for name in ('"nxHttpWrite"', '"nxHttpRequest"', '"nxBlocks"')):
            yield "JS binding policy"


sources = {path: (ROOT / path).read_text() for path in (*NATIVE_FILES, JS)}
for file in (ROOT / JS_DIR).glob("*.nx"):
    if not file.name.endswith(".test.nx"):
        sources[file.relative_to(ROOT).as_posix()] = file.read_text()
for folder in ("compiler/src/native", "compiler/src/driver"):
    for file in (ROOT / folder).rglob("*.nx"):
        sources[file.relative_to(ROOT).as_posix()] = file.read_text()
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
    (LINKER, 'if (values[i].op.startsWith("library:")) {}', "reinterpreted input"),
    (CACHE, 'let name = values[i].op;', "reinterpreted input"),
    (CACHE, 'private libraries: SdkLibraries', "late SDK selection"),
    (LINKER, 'private libraries: SdkLibraries', "late SDK selection"),
    (PROVIDER, 'plan.add(NativeInputKind.Library, "-l" + name);', "premature linker argument"),
    (PROJECT, "import { NativeSelection } from '../native/linker/native-selection.nx';", "extra extraction path"),
    ("compiler/src/driver/test-build.nx", 'let usage = new NativeUsage {};', "extra extraction path"),
    (RUNTIME, 'this.provider.select(root, more, plan);', "separate provider closures"),
    (LIBRARIES, 'this.files.readText(path);', "library resolution"),
    (RUNTIME, 'let calls = new List<CheckedValue> {};', "reinterpreted input"),
    (MODULE, 'if (op.startsWith("library:")) {}', "duplicate instruction reader"),
    (NATIVE, 'this.selection.collect(values, options, dependencies, usage);', "extract once"),
    (PROJECT, 'this.native.inputs(sdk, level, values, options, desktop, plan);', "shared plan"),
    (JS_BUILD, 'let objectPath = item.definition + ".nxi.o";', "JS resolution"),
    (JS_EMIT, 'this.files.readText(path);', "JS SDK input outside selection"),
    (JS_EMIT, 'this.selection.collect(links, values, i, kind, owner);', "JS repeated extraction"),
    (JS_BUILD, 'links.need("scalar-count", site);', "JS plan recomputed"),
    (JS_SELECTION, 'this.imports.owner(path, options);', "JS reinterpreted package"),
    (JS_SELECTION, 'if (name == "nxHttpWrite") {}', "JS binding policy"),
    (JS_SELECTION, 'links.need("nxBlocks", i);', "JS binding policy"),
    (JS_INPUTS, 'let items = new List<ResolvedEdge> {};', "JS reinterpreted package"),
    (JS, 'this.selection.collect(links, values, i, kind, owner);', "JS resolution"),
    (JS, 'let objectPath = item.definition + ".nxi.o";', "JS resolution"),
]:
    assert expected in violations(path, sources[path] + "\n" + change), (path, expected)
    print("rejected", path, expected)
for path, name, expected in [(NATIVE, ".compatibleSdk(", "SDK before selection"),
                             (NATIVE, ".libraries.resolve(", "unresolved library"),
                             (LINKER, "item.search", "unresolved library"),
                             (LIBRARIES, "plan.search(", "library resolution"),
                             (LINKER, "plan: NativePlan", "untyped plan"),
                             (MODULE, ".reachability.prune(", "module roots"),
                             (SELECT, "edge.recordedLink", "object closure"),
                             (SELECT, "units[u] == item.unit", "object closure"),
                             (SELECT, "this.store.receiver(", "selected receiver"),
                             (JS, ".checked(", "JS resolution"),
                             (JS, "if (live.has(i))", "JS resolution"),
                             (JS_SELECTION, "edge.recordedLink == false", "JS source selection"),
                             (JS_SELECTION, "graph.named(name)", "JS source selection"),
                             (JS_INPUTS, "links.need(targets[k], item.site)", "JS SDK closure"),
                             (JS_EMIT, "links.source(j)", "JS unchecked output"),
                             (MODULE, "List<ResolvedEdge>", "untyped handoff")]:
    assert expected in violations(path, sources[path].replace(name, "removed")), (path, expected)
    print("rejected omission", path, name)

# Stream protocols use SDK contracts. Keep the old combined selection and
# direct OpenSSL calls out of the self-hosted path, even in dead branches.
def stream_violations(path, source):
    if path.startswith("compiler/src/native/"):
        if re.search(r'NX_WS_BINARY|(?:service_)?(?:sse|ws|ws_binary|queue)\.c|\bcrypto\b|-lcrypto|digest_openssl', source):
            yield "concrete stream provider"
        if path == RUNTIME:
            for feature, contract in (("Sse", "sse"), ("StreamQueue", "stream_queue"),
                                      ("WebSocket", "ws"), ("WebSocketBinary", "ws_binary")):
                condition = rf'if\s*\(use\.has\(NativeFeature\.{feature}\)\)\s*{{\s*contracts\.add\("{contract}"\);\s*}}'
                if not re.search(condition, source) or source.count(f'"{contract}"') != 1:
                    yield "coupled stream requirements"
    elif re.search(r'openssl/|\b(?:EVP_|SHA1\b|CC_SHA)|-lcrypto|digest_openssl', source, re.I):
        yield "protocol imports provider"
    if path.endswith("naxus_service_web.c") and re.search(r'NX_WS_BINARY|nx_(?:app_)?(?:ws|sse|buffer|enqueue)', source):
        yield "stream in common listener"


protocols = [*sorted((ROOT / "compiler/packages/@naxus/http").glob("*.nx")),
             *(ROOT / f"compiler/runtime/naxus_{name}.c" for name in
               ("ws", "sse", "service_web", "service_sse", "service_stream", "service_queue",
                "service_ws", "service_ws_binary"))]
streams = {k: v for k, v in sources.items() if k.startswith("compiler/src/native/")}
streams.update({file.relative_to(ROOT).as_posix(): file.read_text() for file in protocols})
errors = [(path, reason) for path, source in streams.items() for reason in stream_violations(path, source)]
assert not errors, errors
for path, change, reason in [
    (RUNTIME, 'plan.add(NativeInputKind.Flag, "-DNX_WS_BINARY");', "concrete stream provider"),
    (LINKER, 'inputs = inputs + "|-lcrypto";', "concrete stream provider"),
    ("compiler/runtime/naxus_service_web.c", "#ifdef NX_WS_BINARY", "stream in common listener"),
    ("compiler/runtime/naxus_ws.c", "#include <openssl/evp.h>", "protocol imports provider"),
    ("compiler/packages/@naxus/http/http-socket.nx", "EVP_Digest();", "protocol imports provider"),
]:
    assert reason in stream_violations(path, streams[path] + "\n" + change), (path, reason)
    print("rejected", path, reason)
combined = streams[RUNTIME].replace("use.has(NativeFeature.Sse)",
                                    "this.either(use.has(NativeFeature.Sse), use.has(NativeFeature.WebSocket))")
assert "coupled stream requirements" in stream_violations(RUNTIME, combined)
print("rejected combined SSE and WebSocket selection")


def publication(files):
    pm = "\n".join(files[path] for path in files if path.startswith("tools/pm/"))
    pm = re.sub(r"(?m)^import [^;]+;", "", pm)
    registry = files["tools/pm/src/features/registry/registry.nx"]
    store = files["tooling/src/project/package-store.nx"]
    assert not re.search(r'interfaceFiles|\.profile\(|/out/|[.](?:sources|compiledSource)\b', pm), "past outputs"
    assert not re.search(r'\.entry\(|\.nx["\x27]|\bLoader\b|\.allowedInput\(', pm), "source selection"
    assert "this.compiledSource(" not in store and "if (author)" not in store, "saved inventory"
    publish = registry.split("  publish(")[1].split("  deliver(")[0]
    for needle in ("this.commits.checkout(", "this.restore(", "this.graph.resolve(", "this.publication.request(",
                   "this.child.command(build,", "this.verify(result,", "this.deliver("):
        assert needle in publish, "approved build"
        publish = publish.split(needle)[1]
    assert "this.store.resolved(" in registry, "resolved pins"
    assert "proof != this.publication.evidence(" in registry, "run binding"
    assert 'this.publication.supported(data)' in registry, "all targets"
    for destination in ("this.remote.publish(", 'this.entries.move('):
        assert registry.index("this.verify(temp,") < registry.index(destination), "destination verification"
    assert 'this.temporary.create("", ".naxus-stage-")' in registry, "fresh output"


publication(sources)
check_publication_paths(ROOT, sources)
for path, change, reason in [
    (pm, 'this.interfaceFiles(root);', "past outputs"),
    (pm, 'this.config.profile(data, "release");', "past outputs"),
    (pm, 'this.files.readText(api + ".sources");', "past outputs"),
    (pm, 'this.config.entry(root, data);', "source selection"),
    ("tooling/src/project/package-store.nx", "this.compiledSource(root, file, old);", "saved inventory"),
]:
    try:
        publication({**sources, path: sources[path] + change})
    except AssertionError as e:
        assert str(e) == reason, e
        print("rejected publication mutation", reason)
    else:
        raise AssertionError(change)
registry = "tools/pm/src/features/registry/registry.nx"
for needle in ("this.commits.checkout(", "this.restore(", "this.child.command(build,", "this.verify(result,",
               "this.verify(temp,", "this.store.resolved(", "this.publication.evidence(", "this.publication.supported(data)",
               'this.temporary.create("", ".naxus-stage-")'):
    assert needle in sources[registry]
    try:
        publication({**sources, registry: sources[registry].replace(needle, "removed")})
    except (AssertionError, ValueError):
        print("rejected publication omission", needle)
    else:
        raise AssertionError(needle)


# The PM, offline resolver and author must not disagree on the version gate.
# These are structural checks. Actual SDK inputs are tested by test-native-requirements.
def distribution(files):
    graph = files["package-graph"]
    store = files["package-store"]
    assert "this.graph.select(" in files["package-resolver"], "acquisition"
    assert "this.select(" in graph.split("  resolveProject(")[1], "pin reuse"
    assert "this.store.verify(" in graph.split("  select(")[1].split("  compatible(")[0], "shared selection"
    assert "this.store.verifyPair(dir, api)" in files["package-build"], "author"
    assert "this.store.verifyPair(dir, api)" in files["registry"], "stage"
    assert "return this.verify(" in store.split("  verifyPair(")[1].split("  verify(")[0], "shared pair"
    verify = store.split("  verify(")[1].split("  candidates(")[0]
    assert "text.startsWith(this.format.receipt())" in verify, "receipt"
    assert "this.format.check(" in verify, "definition"
    assert "this.native.check(" in verify, "native"
    assert verify.index("this.format.check(") < verify.index("this.native.check(") < verify.index("this.remember("), "order"
    assert "this.format.header()" in files["public-definition"] and "this.format.header()" in files["native-interface"], "header"
    assert 'this.format.version()' in files["native-requirements"], "format requirement"
    assert not re.search(r"naxus-native-v[123]|nxi-[12]|naxus-source-interface-v[12]|naxus-abi-1", "\n".join(files.values())), "old format"
    assert "if (start < 0) { return -1; }" in files["availability-text"], "origin omitted"
    assert "if (note < 0) { return -1; }" in files["native-interface"], "member omitted"
    assert "if (combined != mask) { return -1; }" in files["native-interface"], "inferred fallback"


wire = {p.stem: p.read_text() for folder in ("tooling/src/project", "tools/pm/src/features", "compiler/src/source")
        for p in (ROOT / folder).rglob("*.nx") if not p.name.endswith(".test.nx")}
wire["package-build"] = (ROOT / "compiler/src/cli/package-build.nx").read_text()
distribution(wire)
for file, needle, reason in [
    ("package-resolver", "this.graph.select(", "acquisition"),
    ("package-graph", "this.select(", "pin reuse"),
    ("package-graph", "this.store.verify(", "shared selection"),
    ("package-build", "this.store.verifyPair(dir, api)", "author"),
    ("registry", "this.store.verifyPair(dir, api)", "stage"),
    ("package-store", "return this.verify(", "shared pair"),
    ("package-store", "text.startsWith(this.format.receipt())", "receipt"),
    ("package-store", "this.format.check(", "definition"),
    ("package-store", "this.native.check(", "native"),
    ("public-definition", "this.format.header()", "header"),
    ("native-requirements", "this.format.version()", "format requirement"),
    ("native-requirements", "naxus-native-v4", "old format"),
    ("availability-text", "if (start < 0) { return -1; }", "origin omitted"),
    ("native-interface", "if (note < 0) { return -1; }", "member omitted"),
    ("native-interface", "if (combined != mask) { return -1; }", "inferred fallback"),
]:
    assert needle in wire[file], needle
    previous = ("naxus-native-v1", "naxus-native-v2", "naxus-native-v3")
    for replacement in previous if reason == "old format" else ("",):
        try:
            distribution({**wire, file: wire[file].replace(needle, replacement)})
        except AssertionError as error:
            assert str(error) == reason, (reason, error)
            print("rejected distribution mutation", reason)
        else:
            raise AssertionError("surviving distribution mutation " + reason)

# A text codec is selected from a checked call. Only its SDK record can
# name the concrete conversion library, including in source-only SDKs.
def codec_violations(path, source):
    if re.search(r'\biconv(?:_\w+)?\b|-liconv|_iconv\.c', source, re.I):
        yield "concrete text provider"
    if path == RUNTIME:
        for feature in ("Utf16Le", "Utf16Be", "Cp932"):
            contract = f'"{feature.lower()}"'
            condition = rf'if\s*\(use\.has\(NativeFeature\.{feature}\)\)\s*{{\s*contracts\.add\({contract}\);\s*}}'
            if not re.search(condition, source) or source.count(contract) != 1:
                yield "coupled codec requirements"


codec_sources = {k: v for k, v in sources.items() if k.startswith("compiler/src/native/")}
for file in [*(ROOT / "compiler/packages/@naxus/io").glob("*.nx"),
             *(ROOT / "compiler/runtime").glob("naxus_io*.[ch]"), ROOT / "compiler/runtime/naxus_text.h"]:
    codec_sources[file.relative_to(ROOT).as_posix()] = file.read_text()
assert not [(p, why) for p, text in codec_sources.items() for why in codec_violations(p, text)]
for path, change in [(RUNTIME, 'if (io) { plan.add(NativeInputKind.Library, "-liconv"); }'),
                     (LINKER, 'inputs = inputs + "|-liconv";'),
                     ("compiler/runtime/naxus_io.c", "#include <iconv.h>")]:
    assert "concrete text provider" in codec_violations(path, codec_sources[path] + "\n" + change)
combined = sources[RUNTIME].replace("use.has(NativeFeature.Utf16Be)", "io")
assert "coupled codec requirements" in codec_violations(RUNTIME, combined)
print("rejected unconditional iconv, inline provider and coupled codec selection")
