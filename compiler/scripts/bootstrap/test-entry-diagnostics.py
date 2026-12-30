"""Check application and public entry diagnostics through the CLI and stdio LSP."""
import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory

helpers = runpy.run_path(str(Path(__file__).with_name("test-public-conditions.py")))
run, write = helpers["run"], helpers["write"]
session, position = helpers["session"], helpers["position"]


def exercise(sdk, app):
    main = app / "src/main.nx"
    write(app / "naxus.toml", 'name="entry"\nversion="1"\n')
    plain = "class App { run() { return 0.0; } }"
    write(main, plain)
    run(sdk, app, "build")
    write(main, "import { ApiApplication, WebApplication, DesktopApplication } from '@naxus/app';\n"
                "import { Available, ApplicationKind } from '@naxus/platform';\n"
                "@Available(ApplicationKind.Cli) " + plain)
    run(sdk, app, "check")
    run(sdk, app, "build")
    cases = [
        ("import { ApiApplication as Api } from '@naxus/app';\n"
         "@|Api() @Api() " + plain, "multiple application decorators"),
        ("@|Application() " + plain, "unsupported application decorator @Application"),
        ("import { Module } from '@naxus/app';\n@|Module({ exports: [] }) " + plain,
         "application cannot export a module"),
        ("import { ApiApplication, Module as Public } from '@naxus/app';\n"
         "@ApiApplication() @|Public({ exports: [] }) " + plain, "application cannot export a module"),
        ("import { ApiApplication as Api, WebApplication as Web } from '@naxus/app';\n"
         "@|Api() @Web() " + plain, "multiple application decorators"),
        ("@|DesktopApplication() " + plain, "missing application import DesktopApplication"),
        ("import { |HttpResponses } from '@naxus/http';\n" + plain, "unknown export"),
        ("|class App {}", "missing method run"),
    ]
    # The parser admits one declaration after the imports.
    write(main, plain + "\n" + plain)
    message = run(sdk, app, "check", error="")
    assert run(sdk, app, "build", error="") == message and message, message
    expected = []
    for marked, reason in cases:
        prefix, suffix = marked.split("|")
        source = prefix + suffix
        write(main, source)
        message = run(sdk, app, "check", error=reason)
        assert run(sdk, app, "build", error=reason) == message
        line, column = prefix.count("\n") + 1, len(prefix.split("\n")[-1]) + 1
        parts = message.splitlines()
        assert parts[:3] == [str(main), str(line), str(column)] and reason in parts[3], message
        messages = [parts[3]]
        if reason == "unknown export":
            messages.append("dependency path: entry -> @naxus/http")
        assert parts[3:] == messages, parts
        expected.append((source, position(prefix), messages))
    write(main, plain)
    env = dict(os.environ, NAXUS_ANALYZER=str(sdk / "bin/naxus-editor"))
    with session(sdk / "bin/naxus-lsp", app, env=env) as wire:
        assert not wire.update(main, opening=True)
        for i, (source, start, messages) in enumerate(expected, 1):
            issues = wire.update(main, 2 * i, source)
            assert [issue["message"] for issue in issues] == messages, (source, issues, messages)
            assert issues[0]["range"]["start"] == start, (source, issues, start)
            if len(issues) > 1:
                assert issues[1]["range"]["start"] == position(""), issues
            assert not wire.update(main, 2 * i + 1, plain)
    assert main.read_text() == plain
    print(len(cases), "application and package entry diagnostics and LSP recovery passed")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        exercise(Path(sys.argv[1]).resolve(), Path(folder).resolve())
