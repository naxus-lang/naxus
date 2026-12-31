"""Trace real compiler, editor and daemon calls in an isolated SDK copy."""
import argparse
from collections import Counter
from itertools import groupby
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
UI = runpy.run_path(str(HERE / "test-ui-roles.py"))
PUBLIC = runpy.run_path(str(HERE / "test-public-conditions.py"))
GUARANTEE = runpy.run_path(str(HERE / "test-public-guarantees.py"))
APPLICATION = runpy.run_path(str(ROOT / "tools/lsp/scripts/test-analysis.py"))
SDK = runpy.run_path(str(HERE / "test-sdk.py"))
position, session = UI["position"], UI["session"]
CONTRACT = runpy.run_path(str(HERE / "analysis_contract.py"))

# Instrument method entries, including the output handoff, not just writes.
OUTPUT = {
    "js": ("codegen/js/js-emitter", "emit"),
    "views": ("codegen/js/js-views", "emit"),
    "scalar": ("codegen/js/js-scalar", "binary"),
    "text": ("codegen/js/js-text", "call"),
    "html": ("codegen/html/html-views", "emit"),
    "desktop": ("codegen/desktop/desktop-emitter", "emit"),
    "native": ("codegen/llvm/emitter", "configured"),
    "body": ("codegen/llvm/body-emitter", "configured"),
    "llvm": ("native/llvm/llvm-backend", "emit"),
    "definition": ("source/public-definition", "render"),
    "accept": ("driver/checked-module", "accept"),
    "module": ("driver/module-build", "write"),
    "object": ("driver/native-module", "build"),
    "publish": ("codegen/js/js-build", "build"),
}
STAGES = {
    "editor": ("cli/editor/main", "run"),
    "worker": ("cli/daemon/request-handler", "handle"),
    "request": ("driver/front-end", "request"),
    "load": ("analysis/analysis", "load"),
    "plan": ("driver/analysis-policy", "plan"),
    "declarations": ("analysis/analysis", "declarations"),
    "application": ("analysis/analysis", "application"),
    "query": ("analysis/editor", "query"),
    "check": ("analysis/analysis", "check"),
    "library": ("driver/module-check", "check"),
    "methods": ("semantic/body/module-methods", "check"),
    "complete": ("driver/module-check", "complete"),
    "freeze": ("source/public-definition", "freeze"),
    "guarantees": ("semantic/effects/type-guarantees", "check"),
    "effects": ("semantic/effects/checked-effects", "check"),
    "web-check": ("template/web-checks", "check"),
    "html-check": ("codegen/html/html-checks", "check"),
    "desktop-check": ("codegen/desktop/desktop-checks", "check"),
    "js-check": ("codegen/js/js-checks", "check"),
    "reach": ("codegen/js/js-reachability", "analyze"),
    "validate": ("driver/front-end", "validate"),
}


def prepare(seed, top):
    for source, dest in [("compiler", "naxus-compiler"), ("tooling", "tooling")]:
        shutil.copytree(ROOT / source / "src", top / dest / "src")
        shutil.copy(ROOT / source / "naxus.toml", top / dest)
    (top / "naxus.workspace.toml").write_text('[packages]\ncompiler="naxus-compiler"\ntooling="tooling"\n')
    src = top / "naxus-compiler/src"
    # The generator comparison cases deliberately exercise the internal JS entry.
    shutil.copyfile(HERE / "fixtures/comparison/application-target.nx",
                    top / "tooling/src/project/application-target.nx")
    CONTRACT["instrument"](src)
    for tag, (file, method) in {**OUTPUT, **STAGES}.items():
        path = src / (file + ".nx")
        code = path.read_text()
        start = code.index(f"\n  {method}(")
        at = code.index(" {\n", start) + 3
        path.write_text(code[:at] + f'    console.log("phase:{tag}");\n' + code[at:])
    for file, line, tag, count in [
        ("source/loader", "let source = this.files.readText(sourcePath);", "read", 1),
        ("template/templates", "let text = this.files.readText(input);", "template", 2),
        ("source/source-parser", "syntax.save(key, source, tokens, nodes);", "parse", 1),
        ("source/source-parser", "this.parser.suiteInto(source, tokens, nodes);", "parse", 1),
        ("project/syntax-image", "this.hits = this.hits + 1;", "image", 1),
        ("source/syntax-cache", "this.hits = this.hits + 1;", "hit", 1),
        ("source/public-definition", "input: this.files.readText(path)", "compare", 1),
        ("codegen/js/js-inputs", "let text = this.files.readText(", "helper", 1),
    ]:
        path = src / (file + ".nx")
        code = path.read_text()
        assert code.count(line) == count, line
        if tag == "compare":
            line = "let cursor = new DefinitionCursor { " + line
        path.write_text(code.replace(line, f'console.log("phase:{tag}"); ' + line))

    sdk = shutil.copytree(seed, top / "sdk")
    # Divert only test markers to an independent trace. The CLI and LSP must
    # parse exactly their normal wire output, even for failed requests.
    console = sdk / "runtime/naxus_console.c"
    source = console.read_text()
    head = "void naxus_console_log_string(const NaxusString *s) {"
    assert source.count(head) == 1
    sink = """
    if (s && s->len >= 6 && !memcmp(s->data, "phase:", 6)) {
        FILE *log = fopen(TRACE_FILE, "a");
        if (!log) abort();
        fprintf(log, "%d %.*s\\n", getpid(), (int)s->len - 6, s->data + 6);
        fclose(log);
        return;
    }
"""
    console.write_text('#include <unistd.h>\n' + source.replace(head, head + sink.replace(
        "TRACE_FILE", json.dumps(str(top / "events")))))
    SDK["build_archives"](sdk)
    # The preview candidate excludes the private macOS adapter and its .m
    # sources. Build it only in the probe, using the workspace SDK recipe.
    if not (sdk / "lib/libnaxus_desktop_debug.a").is_file():
        workspace = runpy.run_path(str(HERE / "build-workspace.py"))
        workspace["build_desktop"](top, sdk, ROOT / "compiler/runtime")
    shutil.copyfile(seed / "bin/naxus-compiler", sdk / "bin/naxus")


def phase(seed, top, part):
    sdk = top / "sdk"
    if part == "prepare":
        runpy.run_path(str(HERE / "test-desktop-structure.py"), run_name="__main__")
        prepare(seed, top)
    elif part == "compiler":
        entry = top / "naxus-compiler/src/main.nx"
        subprocess.run([seed / "bin/naxus-compiler", "build", entry, sdk, top / "probe", "--release"],
                       cwd=top / "naxus-compiler", check=True, timeout=180)
    elif part in ("editor", "daemon"):
        SDK["build_" + part](top, sdk)
    elif part == "verify":
        # The three builders have disjoint outputs. Restore the CLI and
        # publish the probe only after all of them have finished.
        shutil.copyfile(seed / "bin/naxus", sdk / "bin/naxus")
        shutil.copyfile(top / "probe/naxus", sdk / "bin/naxus-compiler")
        verify(sdk, top.parent / "cases")
    else:
        raise ValueError(part)


def observe(sdk, label, run, *, route="", expected=(), stop="Validate", passes=1, signatures=None):
    events = sdk.parent / "events"
    events.write_text("")
    result = run()
    records = [line.split() for line in events.read_text().splitlines()]
    pids = {pid for pid, _ in records}
    tags = [tag for _, tag in records]
    count = Counter(tags)
    assert len(pids) == 1 and count["request"] == 1, (label, records)
    assert count["plan"] == count["load"] == passes, (label, records)
    assert count[stop] == passes, (label, records)
    assert count["partial"] + count["full"] == passes, (label, records)
    if stop != "Query":
        assert count["full"] == count["declarations"] == 1, (label, records)
    for entry in ("editor", "worker"):
        assert count[entry] == int(entry == route), (label, tags)
    assert count["read"] > 0 and count["read"] == count["parse"] + count["hit"] + count["image"], (label, tags)
    output = [tag for tag in tags if tag in OUTPUT]
    assert Counter(output) == Counter(expected), (label, output, tags)
    if output:
        first = tags.index(output[0])
        assert all(tag in OUTPUT for tag in tags[first:]), (label, tags)
        assert count["freeze"] == count["complete"] == count["guarantees"] == 1, tags
        if "module" in output:
            assert count["library"] == count["methods"] == 1, tags
        else:
            assert count["check"] == count["effects"] == count["validate"] == 1, tags
        if "js" in output:
            assert count["js-check"] == count["reach"] == 1, tags
    reads = ("read", "parse", "hit", "image", "template", "compare", "helper")
    if signatures is not None:
        # CLI, editor and daemon may reuse different syntax for the same inputs.
        # Compare the full ordered execution path, including the source reads.
        signatures.append([t for t in tags if t not in ("editor", "worker", "hit", "parse", "image")])
        assert signatures[-1] == signatures[0], (label, signatures[0], signatures[-1])
    stages = []
    for tag, group in groupby(t for t in tags if t not in reads):
        size = len(list(group))
        stages.append(tag if size == 1 else f"{tag}*{size}")
    print(label, *(f"{k}={count[k]}" for k in reads), "stages=" + ",".join(stages),
          "outputs=" + str(len(output)), flush=True)
    return result, pids.pop(), count


def fixtures(work):
    for name in ("web", "route", "html", "desktop"):
        root, page = UI["prepare"](work, name)
        if name == "html":
            # A second instance is valid. Preserve it across edits while
            # testing rollback and recovery with an unsupported HTML element.
            page.write_text(page.read_text() + "<app-comments></app-comments>")
        error = {"desktop": "unsupported desktop binding: attribute", "html": "unsupported element pre",
                 "web": "expected string",
                 "route": "expected fixed router-outlet"}[name]
        matches = [row for row in UI["cases"](name, page.read_text()) if error in row[2]]
        assert len(matches) == 1, (name, error, matches)
        bad, token, reason = matches[0]
        outputs = {"web": ["js", "text", "text", "text", "scalar", "scalar", "views", "publish"], "desktop": ["desktop", "native", "body", "llvm"],
                   "route": ["js", "views", "publish"], "html": ["html", "js", "views", "publish"]}[name]
        product = root / "out/debug" / ("store-search" if name == "desktop" else "main.mjs")
        yield name, root, page, bad, token, reason, product, outputs

    # A server page can pass the HTML checks and then fail JS validation.
    # Neither output may start, even when the caller requested SSR source.
    root, _ = UI["prepare"](work / "late", "html")
    page = root / "main.nx"
    bad = page.read_text().replace("return 0.0;", "let m = new Map<string, string> {}; return 0.0;")
    yield "late", root, page, bad, "new", "NX2603 unsupported JS operation: map:new", (
        root / "out/debug/main.mjs"), ["html", "js", "views", "publish"]

    for name in ("native", "js"):
        root = work / name
        root.mkdir()
        manifest = 'name="sample"\nversion="1"\n'
        (root / "naxus.toml").write_text(manifest + f'target="{name}"\n')
        page = root / "main.nx"
        page.write_text('class App { run(){ let s="𠮷"; console.log(s.length()); return 0.0; } }')
        if name == "js":
            page.write_text(page.read_text().replace("s.length()", "s.length()+1"))
            bad = page.read_text().replace("console.log", "let xs=new List<int> {}; console.log")
            yield name, root, page, bad, "new", "NX2603 unsupported JS operation: list", root / "out/debug/main.mjs", [
                "js", "scalar", "text", "publish"]
        else:
            bad = page.read_text().replace("0.0", "missing")
            yield name, root, page, bad, "m", "missing", root / "out/debug/sample", ["native", "body", "llvm"]

    root = work / "application"
    root.mkdir()
    (root / "naxus.toml").write_text('name="probe"\nversion="1"\n')
    page = root / "main.nx"
    page.write_text(APPLICATION["IMPORT"])
    yield "application", root, page, APPLICATION["CLI"], "HttpServer", (
        "unavailable dependency Cli -> @naxus/http/HttpServer"), root / "out/debug/probe", ["native", "body", "llvm"]

    compiled = ["definition", "accept", "module", "object", "body", "llvm"]
    for key, replace in [("missing", ""), ("conflict", GUARANTEE["cli"])]:
        lib, _, api = GUARANTEE["inputs"](work / key, own=GUARANTEE["api"])
        page = lib / "src/reader.nx"
        bad = page.read_text().replace(GUARANTEE["api"], replace)
        yield key, lib, page, bad, "Reader", GUARANTEE[key], api, compiled

    for source in (False, True):
        name = "source" if source else "compiled"
        lib, app, api = PUBLIC["fixture"](work / name, source=source)
        page = lib / "src/reader.nx"
        bad = page.read_text().replace("return this.build();", 'return "bad";')
        output = compiled[:3] if source else compiled
        yield name, lib, page, bad, '"', "expected int result", api, output
        main = app / "src/main.nx"
        bad = "import { ApiApplication } from '@naxus/app';\n" + main.read_text().replace(
            "class App", "@ApiApplication() class App")
        yield "consumer-" + name, app, main, bad, "Reader", "unavailable dependency Api -> tickets/Reader", (
            api.parents[2] / "shop/debug/shop"), ["native", "body", "llvm"]


def exercise(sdk, case):
    name, root, page, bad, token, reason, product, outputs = case
    good = page.read_text()
    overlay = root / "overlay"
    cli = sdk / "bin/naxus"
    editor = sdk / "bin/naxus-editor"
    paths = {good: [], bad: []}

    def invoke(binary, args, failed):
        p = subprocess.run([binary, *map(str, args)], cwd=root, capture_output=True, text=True, timeout=60)
        assert p.returncode == int(failed), (name, args, p)
        rows = p.stdout.splitlines()
        while rows and rows[0] == "source":
            del rows[:2]
        return rows

    def command(args, failed=False, emits=()):
        rows, _, counts = observe(sdk, name + "/" + args[0], lambda: invoke(cli, args, failed),
                                  expected=emits, stop="Generate" if args[0] == "build" else "Validate",
                                  signatures=paths[bad if failed else good] if args == ["check"] else None)
        if name == "late" and failed:
            assert counts["html-check"] == counts["js-check"] == 1
        if name.startswith("consumer"):
            assert counts["compare"] == int(not failed), (name, counts)
        if name in ("missing", "conflict"):
            assert counts["freeze"] == counts["guarantees"] == 1, (name, counts)
        return rows

    assert command(["check"]) == []
    assert not product.exists()
    if name == "html":
        assert command(["check", "--ssr-source"], emits=["html"])
    command(["build"], emits=outputs)
    saved = product.read_bytes()
    assert saved
    page.write_text(bad)
    error = command(["check"], True)
    assert command(["build"], True) == error and product.read_bytes() == saved
    if name == "late":
        assert command(["check", "--ssr-source"], True) == error
    start = bad.rindex("<" + token) + 1 if token.startswith(("app-", "router-")) else bad.index(token)
    if name in ("native", "application") or name.startswith("consumer"):
        start = bad.rindex(token) if name != "native" else bad.index("missing")
        token = token[0]  # These diagnostics currently point at one source character.
    prefix = bad[:start]
    assert error[:3] == [str(page), str(prefix.count("\n") + 1), str(len(prefix.split("\n")[-1]) + 1)], error
    assert reason in error[3], error
    assert error[4:] == (["span", str(len(token))] if len(token) > 1 else []), error
    span = dict(start=position(prefix), end=position(prefix + token))
    print(name, page.relative_to(root), span, error[3], flush=True)
    for mode in ("off", "fresh", "reuse"):
        page.write_text(good)
        env = dict(os.environ, NAXUS_DAEMON=mode, NAXUS_ANALYZER=str(editor))
        with session(sdk / "bin/naxus-lsp", root, env=env) as client:
            previous = None
            for version, text in enumerate((good, bad, bad, good, good), 1):
                dirty = version in (2, 4)
                if not dirty:
                    page.write_text(text)
                overlay.write_text(text)
                args = ["editor", page, "diagnostics", "0"] + ([page, overlay] if dirty else [])
                label = f"{name}/{mode}/{version}"
                rows, _, _ = observe(sdk, label + "/editor", lambda: invoke(editor, args, text == bad),
                                     route="editor", signatures=paths[text])
                assert rows == (error if text == bad else []), (label, rows)
                issues, pid, counts = observe(sdk, label + "/lsp", lambda: client.update(
                    page, version, text, opening=version == 1), route="editor" if mode == "off" else "worker",
                    signatures=paths[text])
                if version > 1:
                    assert (pid == previous) == (mode != "off"), label
                previous = pid
                if mode != "reuse" or version == 1:
                    assert counts["hit"] == 0, label
                elif version in (2, 3):
                    assert counts["parse"] == int(page.suffix == ".nx"), label
                elif version == 5:
                    assert counts["hit"] == counts["read"], label
                if text == bad:
                    issue, = issues
                    assert issue["range"] == span and issue["message"] == error[3], (label, issue)
                else:
                    assert issues == [], (label, issues)
                assert (page.read_text() != text) == dirty
    assert product.read_bytes() == saved


def verify(sdk, work):
    work.mkdir(parents=True, exist_ok=True)
    CONTRACT["verify"](sdk, work, observe)
    semantics = runpy.run_path(str(HERE / "semantic_diagnostics.py"))
    semantics["verify"](sdk, work, observe)
    for case in fixtures(work):
        exercise(sdk, case)
    app = shutil.copytree(HERE / "fixtures/component-instances", work / "instances", ignore=UI["IGNORE"])
    for tool, args in [("naxus", ["check"]), ("naxus-editor", ["editor", app / "main.nx", "diagnostics", "0"])]:
        observe(sdk, "instances/" + tool, lambda: subprocess.run(
            [sdk / "bin" / tool, *args], cwd=app, check=True, capture_output=True),
            route="editor" if tool == "naxus-editor" else "")
    for mode in ("off", "fresh", "reuse"):
        env = dict(os.environ, NAXUS_DAEMON=mode, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"))
        with session(sdk / "bin/naxus-lsp", app, env=env) as client:
            for version in (1, 2):
                issues, _, counts = observe(sdk, f"instances/{mode}/{version}", lambda: client.update(
                    app / "main.nx", version, (app / "main.nx").read_text(), opening=version == 1), route="editor" if mode == "off" else "worker")
                assert not issues and counts["js-check"] == counts["validate"] == 1
                assert counts["hit"] == (counts["read"] if mode == "reuse" and version == 2 else 0)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    parts = ("prepare", "compiler", "editor", "daemon", "verify")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--part", choices=parts)
    parser.add_argument("--work", type=Path)
    args = parser.parse_args()
    if bool(args.part) != bool(args.work):
        parser.error("a generation phase needs its own work directory")
    signal.alarm(480)
    if args.part:
        phase(args.sdk.resolve(), args.work.resolve() / "probe", args.part)
    else:
        with TemporaryDirectory() as tmp:
            for part in parts:
                phase(args.sdk.resolve(), Path(tmp).resolve() / "probe", part)
