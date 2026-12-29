"""Source ownership along the development SDK's two publication routes."""
import re

REGISTRY = "tools/pm/src/features/registry/registry.nx"
REMOTE = "tools/pm/src/features/registry/remote-registry.nx"
TRANSFER = "tools/pm/src/features/registry/registry-transfer.nx"
TREE = "tools/pm/src/features/registry/commit-tree.nx"
STORE = "tooling/src/project/package-store.nx"
PROOF = "tooling/src/project/publication.nx"
BUILD = "compiler/src/cli/package-build.nx"
DISPATCH = "cli/src/features/dispatch/dispatch.nx"
LOADER = "compiler/src/source/loader.nx"
GRAPH = "compiler/src/source/source-graph.nx"
DIRECT = "compiler/src/driver/direct-inputs.nx"
MODULE = "compiler/src/driver/module-build.nx"
CHECK = "compiler/src/driver/module-check.nx"
COMPILER = (BUILD, LOADER, GRAPH, DIRECT, MODULE, CHECK, "compiler/src/cli/cli.nx",
            "compiler/src/analysis/analysis.nx", "compiler/src/driver/front-end.nx",
            "compiler/src/driver/analysis-input.nx")

# Listing a verified distribution, copying a tree, hashing the complete
# checkout and finding versions are distinct from expanding import edges.
LISTINGS = {
    REMOTE: (("collect", "file"), ("publish", "root")),
    STORE: (("digest", "dir"), ("candidates", "dir")),
    PROOF: (("evidence", "dir"),),
    "tooling/src/project/package-files.nx": (("copyTree", "source"),),
    "cli/src/features/workspace/package-plan.nx": (("tests", "path"),),
}


def method(source, name):
    # Scope positive assertions to the named method. A check in a different
    # method, or a commented-out call, cannot satisfy a missing handoff.
    header = re.search(rf"^  {name}\s*\(", source, re.M)
    assert header, name
    body = re.split(r"^  \w+\s*\(", source[header.end():], maxsplit=1, flags=re.M)[0]
    return " ".join(body.split())


def boundary(path, source):
    assert not re.search(r'\b(?:Parser|SourceParser|Lexer|Loader|NodeKind|SourceGraph|SyntaxCache)\b|'
                         r'\.(?:parser|lexer)\s*\.|@naxus/(?:compiler|parser|lexer|syntax)\b', source), "compiler syntax"
    source = re.sub(r"(?m)^\s*import\s+[^;]+;", "", source)
    # A lone companion must still prevent falling back to raw sources.
    if path == STORE:
        marker = 'this.host.perform("absent", definition + ".sources", "", 0)'
        assert marker in method(source, "present"), "incomplete pair"
        source = source.replace(marker, "", 1)
    assert not re.search(r'\.sources[\x27"]|\bcompiledSource\b|\bauthor\s*:\s*boolean', source), "author inventory"
    # Workspace configuration assigns output directories without reading them.
    if path == "tooling/src/project/package-graph.nx":
        source = source.replace('options.add(".naxus/out/" + name + "/");', "", 1)
    if path == "cli/src/features/workspace/workspace-tasks.nx":
        source = source.replace('args[1].endsWith(".nx")', "", 1)
    assert not re.search(r'\.\s*(?:profile|entry|nearbyEntry)\s*\(|/out/|\binterfaceFiles\b', source), "author output"
    if path != "tooling/src/project/manifest.nx":
        assert not re.search(r'build(?:\.\w+)?/output|["\x27]\.nx["\x27]', source), "input rules"
    allowed = LISTINGS.get(path, ())
    assert len(re.findall(r"\.\s*list\s*\(", source)) == len(allowed), "directory selection"
    for name, arg in allowed:
        assert f"this.files.list({arg})" in method(source, name), "directory selection"
    if path.startswith("tools/pm/"):
        # Adding an early delivery branch must fail even with the approved
        # route still present. Installation also uses an atomic swap.
        assert len(re.findall(r"\.\s*deliver\s*\(", source)) == int(path == REGISTRY), "alternate delivery"
        if path.startswith("tools/pm/src/features/registry/"):
            moves = len(re.findall(r"\.\s*(?:move|exchange)\s*\(", source))
            uploads = len(re.findall(r"\.\s*upload\s*\(", source))
            assert moves + source.count('"swap"') == int(path == REGISTRY), "alternate delivery"
            assert uploads + source.count('"upload"') == {REMOTE: 2, TRANSFER: 1}.get(path, 0), "alternate delivery"
            assert len(re.findall(r"\.\s*publish\s*\(", source)) == int(path == REGISTRY), "alternate delivery"
        # The sole compiler process is package-build. Other commands in
        # the PM materialize the approved commit without interpreting it.
        expected = {TREE: 3, REGISTRY: 1}.get(path, 0)
        assert len(re.findall(r"\.\s*(?:command|runForwarded|replace)\s*\(", source)) == expected, "extra process"
        assert not re.search(r'["\x27](?:sources|imports|task|command)["\x27]', source), "compiler query"


def routes(files):
    def require(path, name, *steps):
        rest = method(files[path], name)
        for step in steps:
            _, found, rest = rest.partition(step)
            assert found, (path, name, step)

    require(DISPATCH, "tool", 'if (cmd == "publish") { return "pm"; }')
    require("cli/src/main.nx", "run", "this.dispatch.tool(cmd)", '"/bin/naxus-" + tool',
            'this.child.replace(file, dir, skip)')
    require("tools/pm/src/main.nx", "run", "this.cli.run(args, options)")
    require("tools/pm/src/package-cli.nx", "run", 'if (cmd == "publish") { return this.registry.publish(root, args); }')
    require(TREE, "checkout", 'head.add("HEAD^{commit}")', 'tree.add("ls-tree")', "tree.add(sha)",
            'read.add("cat-file")', "this.child.command(read, output)")
    require(REGISTRY, "publish", "this.commits.checkout(root, depot, args[4], stage)",
            'let project = stage + "/project"', "this.restore(project, depot)", "this.graph.resolve(project, data, false)",
            'let sdk = this.location.root("NAXUS_SDK")', 'if (sdk == "") { return 1; }',
            'build.add(sdk + "/bin/naxus-compiler")', 'build.add("package-build")',
            "build.add(stage)", "build.add(args[4])", "build.add(args[6])",
            'if (this.child.command(build, "") != 0) { return 1; }', 'let result = stage + "/result"',
            "this.verify(result, data, request, proof)", 'if (reason != "")', 'return 1;',
            "return this.deliver(root, args[2], data, request, proof, result)")
    require("compiler/src/cli/cli.nx", "run", 'if (cmd == "package-build") { return this.packages.run(args); }')
    require(BUILD, "build", "this.input.entry(", 'options.add("/publication")', "options.add(stage)",
            "this.driver.configured(", '"/generated-package"')
    require("compiler/src/driver/analysis-input.nx", "entry", "this.config.entry(root, options)")
    require(BUILD, "run", 'let root = stage + "/project"', 'let dir = stage + "/result"',
            'this.host.perform("absent", dir, "", 0)', 'this.host.perform("absent", stage + "/build"',
            "this.build(stage, root, options)", 'if (kind == "") { return 1; }',
            'let generated = stage + "/build/"', "this.packages.copyFile(generated, api)",
            "this.store.verifyPair(dir, api)", "this.publication.evidence(", 'this.files.writeText(stage + "/proof"')
    require("compiler/src/driver/compiler-driver.nx", "request", "this.front.request(", "this.modules.write(")
    require("compiler/src/driver/front-end.nx", "analyze", "this.inputs.lookup(", "this.analysis.load(",
            "this.modules.check(", "this.inputs.save(")
    require("compiler/src/analysis/analysis.nx", "load", "this.loader.load(graph, entry,")
    require(LOADER, "load", "return this.resolve(graph, id,", "this.parser.parse(", "return this.resolve(graph, id,")
    require(LOADER, "resolve", "if (names < 0)", "this.files.list(file)", "if (entry.isFile)",
            "if (this.allowed(entry.name))", "this.load(graph, childPath,")
    require(GRAPH, "directInputs", "== NodeKind.Import", "if (this.allNodes[j].left < 0) { return false; }")
    require(DIRECT, "save", "if (graph.directInputs() == false) { return false; }")
    require(CHECK, "check", "this.imports.localSources(graph, options)", "this.package(graph, options, local,")
    require(CHECK, "package", "if (local[f] == 1)", "output.input(graph.path(f), digest)")
    require(MODULE, "write", 'let root = publication', 'let dir = "build"', 'if (publication == "")',
            'let content = checked.digest(i)', 'if (publication == "") { let inventory = path + ".sources"',
            "this.store.compiledRecord(project, path, hash)")
    require(REGISTRY, "verify", "this.store.verifyPair(dir, api)", "this.store.resolved(", "this.publication.evidence(")
    require(REGISTRY, "deliver", "this.packages.copyTree(result, temp, 0, false)",
            "this.verify(temp, data, request, proof)", 'if (reason != "")', 'return 1;',
            "this.remote.publish(url, name, version, temp)", 'this.entries.move(temp, dest)')
    require(REMOTE, "publish", 'this.collect(root,', 'this.transfer.upload(dest,',
            'this.transfer.upload(base + "/" + version + "/files", file, 1)')
    require(TRANSFER, "upload", 'this.valid(url)', 'this.environment.value("NAXUS_REGISTRY_URL")',
            'this.environment.value("NAXUS_REGISTRY_TOKEN")', "this.files.upload(url, file, this.limit(metadata), origin, token, metadata == 1)")
    require(STORE, "verify", "this.rawSources(root)", "this.format.check(", "this.sourceRecord(root, definition)",
            "this.native.check(", "this.remember(")


def check_publication_paths(root, sources):
    files = dict(sources)
    for path in COMPILER:
        files[path] = (root / path).read_text()
    for file in (root / "cli/src").rglob("*.nx"):
        files[file.relative_to(root).as_posix()] = file.read_text()
    files = {p: re.sub(r"(?m)^\s*//.*$", "", s) for p, s in files.items()
             if not p.endswith((".test.nx", ".spec.nx"))}
    for path, source in files.items():
        if path.startswith(("cli/", "tooling/", "tools/pm/")):
            try:
                boundary(path, source)
            except AssertionError as error:
                raise AssertionError(f"{path}: {error}") from error
    routes(files)

    for path, needle, replacement, reason in [
        (REGISTRY, "let scratch =", "this.deliver(root, url, data, request, proof, old); let scratch =", "alternate delivery"),
        (REGISTRY, "let scratch =", 'this.host.perform("swap", old, dest, 0); let scratch =', "alternate delivery"),
        (REMOTE, "let rows =", 'this.host.perform("upload", url, old, 0); let rows =', "alternate delivery"),
        (REGISTRY, "let scratch =", 'this.entries.move(old, dest); let scratch =', "alternate delivery"),
        (REMOTE, "let rows =", 'this.transfer.upload(url, old, 0); let rows =', "alternate delivery"),
        (REGISTRY, "let scratch =", "let entries = this.files.list(root); let scratch =", "directory selection"),
        (PROOF, "let tree =", "let old = this.files.list(stage); let tree =", "directory selection"),
        (REMOTE, "this.files.list(root)", "this.files.list(project)", "directory selection"),
        (REGISTRY, "let scratch =", "this.parser.parse(text); let scratch =", "compiler syntax"),
        (PROOF, "class Publication", "import { Parser } from '@naxus/syntax';\nclass Publication", "compiler syntax"),
        (STORE, "let record = definition",
         'let old = this.files.readText(definition + ".sources"); let record = definition', "author inventory"),
        (STORE, 'definition + ".sources"', 'definition + ".other"', "incomplete pair"),
        (REGISTRY, 'stage + "/result"', 'this.config.get(data, "build/output", "out")', "input rules"),
        (REGISTRY, 'build.add("package-build")', 'build.add("imports")', "compiler query"),
        (REGISTRY, "let scratch =", 'this.host.command(scan, ""); let scratch =', "extra process"),
    ]:
        assert needle in files[path], needle
        try:
            boundary(path, files[path].replace(needle, replacement, 1))
        except AssertionError as error:
            assert str(error) == reason, (path, reason, error)
            print("rejected selection mutation", path, reason)
        else:
            raise AssertionError(replacement)

    for path, needle, replacement in [
        (DISPATCH, 'if (cmd == "publish")', 'if (cmd == "old-publish")'),
        (REGISTRY, 'if (this.child.command(build, "") != 0) { return 1; }', 'this.child.command(build, "");'),
        (REGISTRY, 'stage + "/result"', 'root + "/custom/release"'),
        (BUILD, 'stage + "/build/"', 'root + "/custom/debug/"'),
        (LOADER, "this.allowed(entry.name)", "true"),
        (GRAPH, "this.allNodes[j].left < 0", "false"),
        (DIRECT, "graph.directInputs()", "true"),
        (CHECK, "output.input(graph.path(f), digest)", "output.input(graph.path(0), digest)"),
        (MODULE, "let root = publication", "let root = project"),
        (REGISTRY, "this.packages.copyTree(result,", "this.packages.copyTree(root,"),
        (REGISTRY, "this.remote.publish(url, name, version, temp)", "this.remote.publish(url, name, version, root)"),
        (REGISTRY, 'this.entries.move(temp, dest)', 'this.entries.move(root, dest)'),
        (STORE, "this.rawSources(root)", "true"),
    ]:
        assert needle in files[path], needle
        try:
            routes({**files, path: files[path].replace(needle, replacement, 1)})
        except AssertionError as error:
            assert error.args[0][0] == path, error
            print("rejected route mutation", path, needle)
        else:
            raise AssertionError(replacement)
