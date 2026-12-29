"""Exercise the relocated SDK's read-only syntax images with real CLI requests."""
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


PLAIN = 'class App { run() { console.log("ok"); return 0.0; } }\n'
PERMIT = "import { RequestPermit } from '@naxus/http/request-io';\n" + PLAIN
SCOPE = "import { HttpRequestScope } from '@naxus/http';\n" + PLAIN.replace(
    "run()", "constructor(private scope: HttpRequestScope) {} run()")


def workspace(sdk, root):
    # A workspace author can seed two consumers. A stale public definition
    # and the second app's cache must not override the current source.
    lib = root / "labels"
    (lib / "src").mkdir(parents=True)
    (root / "naxus.workspace.toml").write_text('[packages]\nlabels="labels"\none="one"\ntwo="two"\n')
    (lib / "naxus.toml").write_text('name="labels"\nversion="1.0.0"\n')
    (lib / "src/main.nx").write_text("""import { Module } from '@naxus/app';
import { Label } from './label.nx';
@Module({ exports: [Label] }) class Labels {}
""")
    label = lib / "src/label.nx"
    label.write_text('class Label { text(): string { return "one"; } }')
    image = root / ".naxus/cache/labels/syntax"

    def build(member):
        return subprocess.check_output([sdk / "bin/naxus-compiler", "build", "--explain-cache"],
                                       cwd=member, env={**os.environ, "NAXUS_SDK": str(sdk)}, text=True, timeout=60)

    for name in ("one", "two"):
        app = root / name
        (app / "src").mkdir(parents=True)
        (app / "naxus.toml").write_text(f'name="{name}"\nversion="1"\n[dependencies]\nlabels="workspace:labels"\n')
        (app / "src/main.nx").write_text("""import { Label } from 'labels';
class App { constructor(private label: Label) {} run() { return this.label.text(); } }
""")
    build(lib)
    saved = image.read_bytes()
    for app in (root / "one", root / "two"):
        first = build(app)
        assert " parsed 1\n" in first and "syntax shared " in first, first
        assert " parsed 0\n" in build(app)
    product = root / ".naxus/out/two/debug/two"
    assert subprocess.check_output([product]).strip() == b"one"
    label.write_text(label.read_text().replace('"one"', '"two"'))
    edited = build(app)
    assert " parsed 1\n" in edited and str(label) in edited, edited
    assert subprocess.check_output([product]).strip() == b"two"
    assert image.read_bytes() == saved
    build(lib)
    assert image.read_bytes() != saved
    assert " parsed 0\n" in build(app)
    assert subprocess.check_output([product]).strip() == b"two"


def check_package_syntax(original, tmp):
    sdk = shutil.copytree(original, tmp / "relocated sdk")
    env = {**os.environ, "NAXUS_SDK": str(sdk)}
    package = sdk / "packages/@naxus/http"
    image = sdk / "lib/naxus-syntax/http"
    root = tmp / "permit"
    root.mkdir()
    (root / "naxus.toml").write_text('name="permit"\nversion="1"\nentry="main.nx"\n')
    main = root / "main.nx"
    cache = root / ".naxus/cache/self"
    product = root / "out/release/permit"
    syntax = cache / "syntax"
    build = ("build", "--release", "--explain-cache")

    def call(*args, fails=False, tool="naxus"):
        result = subprocess.run([sdk / "bin" / tool, *map(str, args)], cwd=root, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
        assert result.returncode == int(fails), (args, result)
        return result.stdout

    def output(expected=b"ok\n"):
        assert subprocess.check_output([product], timeout=10) == expected
        return product.read_bytes(), (cache / "main.ll").read_bytes()

    def counts(report):
        match = re.search(r"^syntax reused (\d+) parsed (\d+)$", report, re.M)
        shared = re.search(r"^syntax shared (\d+)$", report, re.M)
        assert match, report
        return int(match[1]), int(match[2]), int(shared[1]) if shared else 0

    def rejected(message):
        previous = output(), syntax.read_bytes()
        query = ("editor", main, "inspect", main.read_text().index("{ ") + 3)
        for args, tool in [(("check",), "naxus"), (query, "naxus-editor"),
                           (("compile", main, "--incremental", "-o", root / "test.ll"), "naxus"),
                           (build, "naxus")]:
            error = call(*args, tool=tool, fails=True)
            assert message in error, (args, message, error)
            backup = root / "prior"
            cache.rename(backup)
            try:
                fresh = call(*args, tool=tool, fails=True)
                assert fresh == error, (args, error, fresh)
            finally:
                if cache.exists():
                    shutil.rmtree(cache)
                backup.rename(cache)
        assert previous == (output(), syntax.read_bytes())

    main.write_text(PLAIN)
    assert counts(call(*build)) == (0, 1, 0)
    plain = product.read_bytes()
    main.write_text(PERMIT)
    call("check")
    report = call(*build)
    reused, parsed, shared = counts(report)
    assert reused == shared and shared > parsed > 0, report
    assert product.read_bytes() == plain
    expected = output()
    local = syntax.read_bytes()
    inode = syntax.stat().st_ino
    assert counts(call(*build)) == (reused + parsed, 0, shared)
    assert syntax.stat().st_ino == inode
    compile_ir = ("compile", main, "--incremental", "-o", root / "test.ll")
    call(*compile_ir)
    call(*compile_ir)
    call(*build)

    # A different public feature is still required to parse. One changed
    # file may be cached locally, but must disappear when the SDK is restored.
    events = package / "http-events.nx"
    original_events = events.read_bytes()
    events.write_bytes(original_events + b"\n// edit\n")
    changed = call(*build)
    assert counts(changed) == (reused + parsed - 1, 1, shared - 1), changed
    assert str(events) in changed and output() == expected
    assert syntax.stat().st_size > len(local)
    assert counts(call(*build)) == (reused + parsed, 0, shared - 1)
    events.write_bytes(original_events)
    assert counts(call(*build)) == (reused + parsed, 0, shared)
    assert syntax.read_bytes() == local
    events.write_bytes(original_events + b"\nclass Broken {")
    rejected("parse")
    main.write_text(PLAIN)
    call("check")
    assert counts(call(*build)) == (0, 1, 0)
    assert product.read_bytes() == plain
    events.write_bytes(original_events)
    main.write_text(PERMIT)
    call(*build)
    events.unlink()
    rejected("http-events.nx")
    events.write_bytes(original_events)
    module = package / "request-io-module.nx"
    prior = module.read_text()
    module.write_text(prior.replace('path: "request-io"', 'path: "request-v2"'))
    rejected("unknown export")
    module.write_text(prior)
    assert counts(call(*build)) == (reused + parsed, 0, shared)
    assert output() == expected

    # A missing image or invalid ownership must only cost a fresh parse.
    # A different compiler's image is also unusable with a matching stamp.
    saved = image.read_bytes()
    stamp = image.with_name(".http.naxus-sha256")
    for bad in (None, saved[:-1], b"syntax-v1-" + b"0" * 64 + saved[74:]):
        call("clean")
        if bad is None:
            image.unlink()
        else:
            image.write_bytes(bad)
            if len(bad) == len(saved):
                stamp.write_text(sha256(bad).hexdigest())
        fallback = call(*build)
        assert counts(fallback)[1] > parsed and syntax.stat().st_size > len(local), fallback
        assert output() == expected
        image.write_bytes(saved)
        stamp.write_text(sha256(saved).hexdigest())
        assert counts(call(*build)) == (reused + parsed, 0, shared)
        assert syntax.read_bytes() == local

    main.write_text(SCOPE)
    call(*build)
    scope = package / "http-request-scope.nx"
    text = scope.read_text()
    scope.write_text("import { Available, ApplicationKind } from '@naxus/platform';\n"
                     "@Available(ApplicationKind.Api)\n" + text)
    rejected("unavailable dependency Cli")
    scope.write_text(text)
    call("check")
    call(*build)
    assert str(scope) in call("editor", main, "inspect", SCOPE.index("HttpRequestScope") + 1, tool="naxus-editor")

    # Check a real output change in a private SDK, including a same-length
    # edit and a clean rebuild at identical paths.
    main.write_text(SCOPE.replace('"ok"', 'this.scope.label()'))
    previous = None
    for word in ("one", "two", "one"):
        scope.write_text('class HttpRequestScope { label(): string { return "' + word + '"; } }\n')
        call("check")
        assert str(scope) in call("editor", main, "inspect", main.read_text().index("label") + 1, tool="naxus-editor")
        call(*compile_ir)
        ir = (root / "test.ll").read_bytes()
        call(*build)
        result = output(word.encode() + b"\n"), ir
        if previous:
            assert all(a != b for a, b in zip(previous[0], result[0])) and previous[1] != ir
        previous = result
        call("clean")
        call(*compile_ir)
        call(*build)
        assert result == (output(word.encode() + b"\n"), (root / "test.ll").read_bytes())
    scope.write_text(text)
    call("clean")
    assert not syntax.exists() and image.read_bytes() == saved
    workspace(sdk, tmp / "syntax-workspace")
    print("SDK syntax reuse, dependency edits, rejection, fallback and clean passed", flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        check_package_syntax(Path(sys.argv[1]).resolve(), Path(folder).resolve())
