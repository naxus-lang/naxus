"""Check the actual driver plan across transports using test-generation's probe."""
import os
from pathlib import Path
import runpy

from lsp_client import session

analysis = runpy.run_path(str(Path(__file__).with_name("test-analysis.py")))
invoke, diagnostic = analysis["invoke"], analysis["diagnostic"]
APP = "import { Unused } from './unused.nx';\n" + analysis["APP"]


def instrument(src):
    # Read the plan *after* selection, without deriving it from the command.
    path = src / "driver/front-end.nx"
    code = path.read_text()
    start = "let plan = this.policy.plan(graph, options, command, stop);"
    assert code.count(start) == 1
    markers = [start]
    for field, enum, values in [
        ("entry", "AnalysisEntry", ("Application", "Module", "Suite", "TestRunner")),
        ("stop", "AnalysisStop", ("Query", "Validate", "Generate")),
    ]:
        for value in values:
            markers.append(f'if (plan.{field} == {enum}.{value}) {{ console.log("phase:{value}"); }}')
    markers += [
        'if (plan.javascript) { console.log("phase:JS"); } else { console.log("phase:Native"); }',
        'if (graph.resolved()) { console.log("phase:full"); } else { console.log("phase:partial"); }',
    ]
    path.write_text(code.replace(start, "\n    ".join(markers)))


def navigation(sdk, root, observe, label, client, route, args, target):
    main = root / "src/main.nx"
    for mode, kind, marker, reads in [
        ("inspect", "definition", ".m|ake", 2),
        ("complete", "completion", ".|make", 3),
    ]:
        cursor = APP.index(".make") + marker.index("|")
        result, _, single = observe(sdk, label + "/" + mode, lambda: invoke(
            root, sdk / "bin/naxus-editor", "editor", main, mode, cursor, *args), route="editor", stop="Query")
        assert result[0] == 0 and b"Reader.make" in result[1], result
        reply, _, wire = observe(sdk, label + "/" + kind, lambda: client.query(
            kind, main, APP, "reader" + marker), route=route, stop="Query")
        if kind == "definition":
            location, = reply
            assert location["uri"] == (root / "src/reader.nx").as_uri(), reply
        else:
            assert "make" in {item["label"] for item in reply}, reply
        for counts in (single, wire):
            assert counts["Application"] == counts[target] == counts["Query"] == counts["query"] == 1, counts
            assert counts["read"] == reads and counts["partial"] == int(mode == "inspect"), counts
            assert counts["check"] == counts["validate"] == counts["declarations"] == 0, counts


def entries(sdk, root, observe):
    cli, editor = sdk / "bin/naxus", sdk / "bin/naxus-editor"
    main = root / "src/main.nx"
    suite = root / "src/reader.test.nx"
    overlay = root / "buffer"
    # Change entry kind on the same URI, first only in memory and then on disk.
    for mode in ("off", "fresh", "reuse"):
        env = dict(os.environ, NAXUS_ANALYZER=str(editor), NAXUS_DAEMON=mode)
        main.write_text(analysis["MODULE"])
        suite.write_text(analysis["SUITE"])
        route = "editor" if mode == "off" else "worker"
        with session(sdk / "bin/naxus-lsp", root, env=env) as client:
            versions = {main: 0, suite: 0}
            for kind, target, text in [
                ("Application", "Native", APP),
                ("Module", "Native", analysis["MODULE"]),
                ("Application", "JS", APP),
                ("Suite", "Native", analysis["SUITE"].replace("1, 1", "2, 2")),
            ]:
                page = suite if kind == "Suite" else main
                if page == suite:
                    # Keep one open document per diagnostic invocation.
                    assert client.update(main, None) == []
                (root / "naxus.toml").write_text(analysis["MANIFEST"] + f'target="{target.lower()}"\n')
                label = f"plan/{mode}/{kind}/{target}"
                original = page.read_text()
                overlay.write_text(text)
                signatures = []

                def compare(name, run, route=""):
                    result, _, counts = observe(sdk, label + "/" + name, run, route=route, signatures=signatures)
                    assert (result if name.startswith("lsp") else diagnostic(result)) == [], (label, result)
                    for stage in (kind, target, "Validate", "full", "declarations"):
                        assert counts[stage] == 1, (label, stage, counts)
                    app = kind == "Application"
                    assert counts["application"] == counts["check"] == counts["validate"] == int(app), counts
                    assert counts["js-check"] == int(target == "JS"), counts
                    assert counts["library"] == counts["methods"] == int(kind == "Module"), counts

                for state in ("buffer", "saved"):
                    args = ["editor", page, "diagnostics", 0]
                    if state == "buffer":
                        args.extend([page, overlay])
                    else:
                        page.write_text(text)
                        files = [suite] if page == suite else []
                        compare("check", lambda: invoke(root, cli, "check", *files))
                    compare("editor-" + state, lambda: invoke(root, editor, *args), "editor")
                    versions[page] += 1
                    version = versions[page]
                    compare("lsp-" + state, lambda: client.update(page, version, text, opening=version == 1), route)
                    if kind == "Application":
                        navigation(sdk, root, observe, label + "/" + state, client, route, args[4:], target)
                    assert page.read_text() == (original if state == "buffer" else text)
    assert not (root / "out").exists()
    result, _, counts = observe(sdk, "plan/test-runner", lambda: invoke(root, cli, "test", "--all"),
                                expected=("native", "body", "llvm"), stop="Generate")
    assert result[0] == 0 and b"1 passed, 0 failed" in result[1], result
    assert counts["TestRunner"] == counts["Native"] == counts["Generate"] == 1, counts


def queries(sdk, root, observe):
    main, reader = root / "src/main.nx", root / "src/reader.nx"
    main.write_text(APP)
    (root / "naxus.toml").write_text(analysis["MANIFEST"])
    daemon = analysis["Session"](sdk, "--reuse", "--cli", cwd=root)

    def request(name, *args, reads, partial=0, passes=1):
        query = args[0] == "editor" and args[2] != "diagnostics"
        result, pid, counts = observe(sdk, "closure/" + name, lambda: daemon.run(*args),
                                      route="worker", passes=passes, stop="Query" if query else "Validate")
        assert int(pid) == daemon.process.pid, (name, pid)
        assert counts["Application"] == counts["Native"] == passes, counts
        assert counts["partial"] == partial and counts["full"] == passes - partial, counts
        assert counts["read"] == reads == int(daemon.hits) + int(daemon.misses), counts
        if query:
            assert counts["Query"] == counts["query"] == passes, counts
            assert counts["declarations"] == counts["check"] == counts["validate"] == 0, counts
        else:
            assert counts["Validate"] == counts["declarations"] == counts["check"] == 1, counts
        return result

    try:
        inspect = ("editor", main, "inspect", APP.index(".make") + 2)
        assert diagnostic(request("before", "check", reads=3)) == []
        for label, source in (("broken", analysis["BAD"]), ("fixed", analysis["READER"])):
            reader.write_text(source)
            result = request(label + "/inspect", *inspect, reads=2, partial=1)
            assert result[0] == 0 and b"Reader.make" in result[1], result
            expected = [str(reader), "2", "24", "expected int result"] if label == "broken" else []
            for args in (("editor", main, "diagnostics", 0), ("check",)):
                assert diagnostic(request(label + "/" + args[0], *args, reads=3)) == expected
                assert int(daemon.hits) == 3
        overlay = root / "missing"
        overlay.write_text(APP.replace(".make", ".gone"))
        # The second load must keep the overlay, drop the narrowing hint and
        # stop at Query. Falling back to saved text would return Reader.make.
        result = request("widen", *inspect, main, overlay, reads=2 + 3, partial=1, passes=2)
        assert result[0] == 0 and b"Reader.make" not in result[1], result
        result = request("completion", "editor", main, "complete", APP.index(".make") + 1, reads=3)
        assert result[0] == 0 and b"Reader.make" in result[1], result
        assert diagnostic(request("after", "check", reads=3)) == []
        assert not (root / ".naxus").exists() and not (root / "out").exists()
    finally:
        daemon.close()


def verify(sdk, work, observe):
    for test in (queries, entries):
        root = work / test.__name__
        (root / "src").mkdir(parents=True)
        (root / "src/reader.nx").write_text(analysis["READER"])
        (root / "src/unused.nx").write_text("class Unused {}")
        test(sdk, root, observe)
