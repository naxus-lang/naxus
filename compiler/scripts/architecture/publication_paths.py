"""Source ownership for registry publication and pinned release verification."""
import re

REGISTRY = "tools/pm/src/features/registry/registry.nx"
REMOTE = "tools/pm/src/features/registry/remote-registry.nx"
TRANSFER = "tools/pm/src/features/registry/registry-transfer.nx"
TREE = "tools/pm/src/features/registry/commit-tree.nx"
TRIAL = "tools/pm/src/features/release/release-trial.nx"
HISTORY = "tools/pm/src/features/release/release-history.nx"
METADATA = "tools/pm/src/features/release/release-metadata.nx"
CALLER = "tools/pm/src/features/release/release-workflow.nx"
RESOLVER = "tools/pm/src/features/resolve/package-resolver.nx"
WORKFLOW = ".github/workflows/package.yml"
STORE = "tooling/src/project/package-store.nx"
PROOF = "tooling/src/project/publication.nx"
ATTACHMENT = "tooling/src/project/native-attachment.nx"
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
    ATTACHMENT: (("render", "folder"), ("verify", "core"), ("verify", "dir")),
    METADATA: (("verify", "dir"),),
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
        marker = 'this.info.isMissing(definition + ".sources") == false'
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
        if path.startswith("tools/pm/src/features/release/"):
            assert not re.search(r"\.\s*(?:upload|publish|exchange)\s*\(", source), "alternate delivery"
            assert len(re.findall(r"\.\s*move\s*\(", source)) == int(path == CALLER), "alternate delivery"
        # One compiler build, a version query and bounded Git operations.
        expected = {TREE: 3, REGISTRY: 1, HISTORY: 5, TRIAL: 1}.get(path, 0)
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
    require("tools/pm/src/package-cli.nx", "run", 'if (args[1] == "--workflow") { return this.workflow.install(root, args); }',
            'if (cmd == "publish") { return this.registry.publish(root, args); }')
    require("tools/pm/src/package-cli.nx", "edit", "this.trial(root, args, 3, checked)",
            "this.resolver.resolve(root, checked, true, true, false)", "this.files.replaceText(file, after)")
    require(TREE, "checkout", 'head.add("HEAD^{commit}")', 'tree.add("ls-tree")', "tree.add(sha)",
            'read.add("cat-file")', "this.child.command(read, output)")
    require(REGISTRY, "publish", "this.trial.valid(args)", "this.commits.checkout(root, depot, args[4], stage)",
            'let project = stage + "/project"', 'this.trial.assign(project, args)', "this.publication.supported(data)",
            "this.trial.prepare(depot, stage, args, mirror, id, data)", "this.restore(project, depot)", "this.graph.resolve(project, data, false)",
            'let sdk = this.location.root("NAXUS_SDK")', 'if (sdk == "") { return 1; }',
            'build.add(sdk + "/bin/naxus-compiler")', 'build.add("package-build")',
            "build.add(stage)", "build.add(args[4])", "build.add(args[6])",
            'if (this.child.command(build, "") != 0) { return 1; }', 'let result = stage + "/result"',
            'this.verify(result, stage + "/naxus-native", data, request, proof)', 'if (reason != "")', 'return 1;',
            "this.trial.decide(stage, args, data, sdk)", 'if (record == "")',
            'if (args[9] == "--plan") { return 0; }', 'if (args[9] == "--verify")', 'return 0;',
            'if (args[9] != "--approve") { return 1; }', 'this.trial.current(depot, stage, args, data)',
            'data.add("/release-metadata"); data.add(record)',
            "return this.deliver(root, args[2], data, request, proof, result)")
    require(TRIAL, "prepare", "this.history.clean(", "this.trust.repository(", "this.trust.workflow(", "this.history.base(",
            "this.metadata.accepts(", "this.resolver.restorePinned(")
    require(TRIAL, "decide", 'let dir = stage + "/result"', "this.store.releaseDetails(", "this.changes.compare(",
            "this.releases.next(", "this.history.available(", "if (base != args[10])", "if (next != args[11])",
            "if (approval != args[12])", 'command.add("--version")', "this.child.command(command,", "this.metadata.render(")
    require(HISTORY, "base", "this.tagged(", "this.ancestor(", "published.length() != known",
            "this.ancestor(root, ancestors[b].commit, best.commit)")
    require(TRIAL, "current", "this.history.clean(", "this.trust.snapshot(", "this.remote.index(", "this.history.base(")
    require(RESOLVER, "solve", "this.trust.complete(", "this.remote.fetch(url, root, name, version, release)",
            "this.metadata.accepts(", "this.graph.select(", "this.graph.compatible(")
    require(RESOLVER, "restorePinned", "this.graph.pins(", 'state.add("/release-trust"); state.add(snapshot)',
            'this.solve(mirror, "", state, 0, pins, false, false,', "this.importer.install(project, state)")
    require(METADATA, "verify", "this.sha.file(path) != proof.digest", "this.render(dir, repo, proof.name, proof.version,",
            "proof.commit, proof.run", "if (text != expected) { return false; }")
    require(METADATA, "render", "this.store.verifyPair(", "this.store.releaseDetails(", "this.json.encode(fields)")
    require(CALLER, "caller", 'workflow_dispatch:', 'contents: read', 'naxus-lang/naxus/.github/workflows/package.yml@" + sha')
    require(CALLER, "install", "this.pin(args[2])", 'this.entries.move(temp + "/caller", path)',
            "this.files.readText(path) != this.caller(args[4])", "this.files.replaceText(path, body)")
    require("compiler/src/cli/cli.nx", "run", 'if (cmd == "package-build") { return this.packages.run(args); }')
    require(BUILD, "build", "this.input.entry(", 'options.add("/publication")', "options.add(stage)",
            "this.driver.configured(", '"/generated-package"')
    require("compiler/src/driver/analysis-input.nx", "entry", "this.config.entry(root, options)")
    require(BUILD, "run", 'let root = stage + "/project"', 'let dir = stage + "/result"',
            'this.info.isMissing(dir) == false', 'this.info.isMissing(stage + "/build") == false',
            "this.build(stage, root, options)", 'if (kind == "") { return 1; }',
            'let generated = stage + "/build/"', "this.packages.copyFile(generated, api)",
            "this.store.verifyPair(dir, api)", "this.publication.evidence(", 'this.files.writeText(stage + "/proof"')
    require("compiler/src/driver/compiler-driver.nx", "request", "this.front.request(", "this.modules.write(")
    require("compiler/src/driver/front-end.nx", "analyze", "this.inputs.lookup(", "this.analysis.load(",
            "this.modules.check(", "this.inputs.save(")
    require("compiler/src/analysis/analysis.nx", "load", "this.loader.load(graph, entry,")
    require(LOADER, "load", "return this.read(graph, input,", "this.plainInputs(options)")
    require(LOADER, "read", "return this.resolve(graph, id,", "if (plain)",
            "this.parser.parse(path, sourcePath, source, suite, empty,",
            "this.parser.parse(path, sourcePath, source, suite, options,", "return this.resolve(graph, id,")
    require(LOADER, "resolve", "if (names < 0)", "this.files.list(file)", "if (entry.isFile)",
            "if (this.allowed(entry.name))", "this.read(graph, childPath,", "this.read(graph, file,")
    require(GRAPH, "directInputs", "== NodeKind.Import", "if (this.readNode(j).left < 0) { return false; }")
    require(DIRECT, "save", "if (graph.directInputs() == false) { return false; }")
    require(CHECK, "check", "this.imports.localSources(graph, options)", "this.package(graph, options, packages, local,")
    require(CHECK, "package", 'if (this.config.get(options, "/public-package", "") != "")',
            'standard = this.paths.canonical(packages) + "/@naxus/"', 'this.signatures.distribution(graph, local, edges, standard)',
            "if (local[f] == 1)", "output.input(graph.path(f), digest)")
    require(MODULE, "write", 'let root = publication', 'let dir = "build"', 'if (publication == "")',
            'let content = checked.digest(i)', 'if (publication == "") { let inventory = path + ".sources"',
            "this.store.compiledRecord(project, path, hash)")
    require(PROOF, "evidence", 'if (entries.length() != 4) { return ""; }', "this.store.digest(dir, 0)")
    require(BUILD, "run", 'this.publication.evidence(', 'this.attach(stage, args[5]',
            'this.files.writeText(stage + "/attachment-proof", this.sha.text(evidence + hash))')
    require(BUILD, "attach", 'let root = stage + "/project"', 'let dir = stage + "/naxus-native"',
            "this.darwin.search(stage, input)", "this.links.resolve(root, input)",
            "this.darwin.visit(root, origin, path, folder, seen, 0)",
            'this.attachment.render(stage + "/result", dir, data, id)', 'this.files.writeText(dir + "/receipt", receipt)')
    require(ATTACHMENT, "render", 'let folder = dir + "/" + this.target()', 'this.files.list(folder)',
            'this.sha.file(folder + "/" + part.name)', "this.sha.text(text)")
    require(ATTACHMENT, "verify", 'dir == core + "/naxus-native"', 'this.files.list(core).length() != 5',
            'this.files.list(dir).length() != 2', 'this.files.readText(dir + "/receipt")',
            'this.render(core, dir, data, origin) != text')
    require(REGISTRY, "verify", "this.store.verifyPair(dir, api)", "this.store.resolved(", "this.publication.evidence(",
            'this.attachment.verify(dir, extra, options, origin)', 'this.sha.text(proof + this.sha.file(extra + "/receipt")) != expected')
    require("tooling/src/project/package-graph.nx", "select", 'this.store.verify(path,',
            'let extra = path + "/naxus-native"', 'this.attachment.verify(path, extra, data, "")', 'this.edges(name, data, state, false)')
    require(REGISTRY, "deliver", "this.packages.copyTree(result, temp, 0, false)",
            "this.verify(temp, extra, data, request, proof)", 'if (reason != "")', 'return 1;',
            'if (network) { return 1; }', 'let target = temp + "/naxus-native"',
            "this.packages.copyTree(extra, target, 0, false)", "this.attachment.verify(temp, target, data, origin)",
            'this.sha.text(proof + this.sha.file(target + "/receipt")) != this.config.get(data, "/attachment-proof", "")',
            'temp + "/naxus-package.json"', "this.files.writeText(file, metadata)", "this.sha.file(file) != this.sha.text(metadata)",
            "this.remote.publish(url, name, version, temp)", 'this.entries.move(temp, dest)')
    require(REMOTE, "publish", 'this.collect(root,', 'this.transfer.upload(dest,',
            'this.transfer.upload(base + "/" + version + "/files", file, 1)')
    require(TRANSFER, "upload", 'this.valid(url)', 'this.environment.value("NAXUS_REGISTRY_URL")',
            'this.environment.value("NAXUS_REGISTRY_TOKEN")', "this.files.upload(url, file, this.limit(metadata), origin, token, metadata == 1)")
    require(STORE, "verify", "this.rawSources(root)", "this.format.check(", "this.sourceRecord(root, definition)",
            "this.native.check(", "this.remember(")


def workflow(text):
    assert re.findall(r"^  (\w+):$", text, re.M) == ["workflow_call", "verify"]
    assert "contents: read" in text and "write" not in text
    assert text.count("persist-credentials: false") == 3
    assert text.count("uses:") == len(re.findall(r"uses: actions/checkout@[0-9a-f]{40}$", text, re.M)) == 3
    assert "ref: ${{ job.workflow_sha }}" in text and "ref: ${{ inputs.commit }}" in text
    assert "ref: ${{ inputs.fixture }}" in text
    assert "NAXUS_TRIAL_REPOSITORY: ${{ github.repository }}" in text
    assert "NAXUS_TRIAL_FIXTURE: ${{ inputs.fixture }}" in text
    assert "NAXUS_TRIAL_FIXTURE_HEAD: ${{ steps.evidence.outputs.commit }}" in text
    # No arbitrary hooks, second PM, source selection or publication from YAML.
    commands = [line.strip() for line in text.splitlines() if line.startswith("          ") and
                not re.match(r"^          [\w-]+: ", line)]
    assert text.count("run:") == 2 and commands == [
        "brew install mise openssl@3 zstd", "mise trust", "mise install", "mise run package-mise",
        'sdk="$(cat ../naxus/compiler/out/self-hosted/stages)/candidate"',
        '"$sdk/bin/naxus" publish --trial ../fixture/registry --commit "$TARGET" \\',
        '--run "$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT" --trust ../fixture/trust \\',
        '--verify "$BASE" "$VERSION" "$APPROVAL" "$BUMP"']


def check_publication_paths(root, sources):
    yaml = (root / WORKFLOW).read_text()
    workflow(yaml)
    for old, new in [("workflow_call:", "push:"), ("--verify", "--approve"),
                     ("steps.evidence.outputs.commit", "inputs.fixture"), ("job.workflow_sha", "github.sha"),
                     ('--commit "$TARGET"', '--commit HEAD'), ("mise install", "find . -name '*.nx'"),
                     ("mise trust", "cp -R ../author/out/release ./result"), ("contents: read", "contents: write")]:
        assert old in yaml
        try:
            workflow(yaml.replace(old, new))
        except AssertionError:
            print("rejected workflow mutation", new)
        else:
            raise AssertionError(new)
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
        (TRIAL, "let change =", "this.transfer.upload(url, old, 0); let change =", "alternate delivery"),
        (TRIAL, "let change =", 'this.files.list(project); let change =', "directory selection"),
        (HISTORY, "let status =", 'this.child.command(scan, ""); let status =', "extra process"),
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
        (TRIAL, 'stage + "/result"', 'root + "/custom/release"'),
        (TRIAL, "this.metadata.accepts(", "skip("),
        (TRIAL, "this.resolver.restorePinned(", "skip("),
        (TRIAL, "if (approval != args[12])", "if (false)"),
        (BUILD, "this.sha.text(evidence + hash)", "hash"),
        (PROOF, "entries.length() != 4", "entries.length() < 4"),
        (REGISTRY, "this.attachment.verify(temp, target, data, origin)", '""'),
        (ATTACHMENT, 'let folder = dir + "/" + this.target()', 'let folder = core'),
        (ATTACHMENT, "this.render(core, dir, data, origin) != text", "false"),
        (REGISTRY, "this.trial.decide(", "skip("),
        (REGISTRY, "this.trial.current(", "skip("),
        ("tools/pm/src/package-cli.nx", "this.resolver.resolve(root, checked, true, true, false)", "true"),
        (RESOLVER, "this.trust.complete(", "skip("),
        (RESOLVER, "this.remote.fetch(url, root, name, version, release)", "this.remote.fetch(url, root, name, version, false)"),
        (RESOLVER, 'this.solve(mirror, "", state, 0, pins, false, false,', 'this.solve(mirror, "", state, 0, pins, true, true,'),
        (TRIAL, "this.trust.workflow(", "skip("),
        (REGISTRY, 'if (args[9] != "--approve")', "if (false)"),
        (REGISTRY, 'temp + "/naxus-package.json"', 'old + "/naxus-package.json"'),
        (HISTORY, "this.tagged(", "skip("),
        (RESOLVER, "this.metadata.accepts(", "skip("),
        (METADATA, "this.sha.file(path) != proof.digest", "false"),
        (CALLER, "workflow_dispatch:", "push:"),
        (DISPATCH, 'if (cmd == "publish")', 'if (cmd == "old-publish")'),
        (REGISTRY, 'if (this.child.command(build, "") != 0) { return 1; }', 'this.child.command(build, "");'),
        (REGISTRY, 'stage + "/result"', 'root + "/custom/release"'),
        (BUILD, 'stage + "/build/"', 'root + "/custom/debug/"'),
        (LOADER, "this.plainInputs(options)", "true"),
        (LOADER, "source, suite, options, syntax,", "source, suite, empty, syntax,"),
        (LOADER, "this.allowed(entry.name)", "true"),
        (GRAPH, "this.readNode(j).left < 0", "false"),
        (DIRECT, "graph.directInputs()", "true"),
        (CHECK, 'this.paths.canonical(packages) + "/@naxus/"', 'this.paths.canonical(packages)'),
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
