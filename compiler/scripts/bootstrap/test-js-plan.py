"""Compare the checked package closure and the actual JavaScript, including warm rebuilds."""
from contextlib import closing
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

import public_references as refs

write = refs.write
PROFILES = (("debug", ()), ("release", ("--release",)))


def invoke(sdk, project, *args, error=None):
    result = subprocess.run([sdk / "bin/naxus", *args], cwd=project, capture_output=True,
                            text=True, timeout=60, env=dict(os.environ, NAXUS_BOOTSTRAP_TRACE="1"))
    assert result.returncode == int(error is not None), result
    if error:
        assert error in result.stdout + result.stderr, result
    if 'target="js"' in (project / "naxus.toml").read_text():
        assert all(token not in result.stderr for token in ("link\t", ".nxi.o", "libnaxus_", "-liconv")), result
    return result.stdout.strip()


def reject(sdk, app, reason, *flags):
    error = invoke(sdk, app, "check", error=reason)
    assert invoke(sdk, app, "build", *flags, error=reason) == error
    return error


def execute(product, expected):
    command = ["node", product] if product.suffix == ".mjs" else [product]
    result = subprocess.run(command, text=True, capture_output=True, timeout=10)
    assert (result.returncode, result.stdout, result.stderr) == (0, expected, ""), result
    return product.read_bytes()


def runtime(sdk, root):
    app = root / "runtime"
    write(app / "naxus.toml", 'name="demo"\nversion="1"\ntarget="js"\n')
    main = app / "src/main.nx"
    write(main, """class App {
  run() { let name = "𠮷a"; console.log(name.length()); return 0.0; }
}
""")
    helper = sdk / "runtime/js/scalar-count.mjs"
    original = helper.read_bytes()
    for profile, flags in PROFILES:
        js = app / "out" / profile / "main.mjs"
        invoke(sdk, app, "build", *flags)
        saved = execute(js, "2\n")
        assert saved.count(original) == 1
        helper.unlink()
        try:
            failure = reject(sdk, app, "scalar-count", *flags)
            assert js.read_bytes() == saved
            invoke(sdk, app, "clean")
            assert reject(sdk, app, "scalar-count", *flags) == failure
            assert not js.exists()
        finally:
            helper.write_bytes(original)
        invoke(sdk, app, "build", *flags)
        assert execute(js, "2\n") == saved
        # The SDK can change while the daemon reuses the entire syntax tree.
        with closing(refs.nav["Session"](sdk, "--reuse", "--cli", cwd=app)) as worker:
            assert worker.run("build", *flags)[0] == 0
            changed = original + b"// revised scalar conversion\n"
            helper.write_bytes(changed)
            try:
                assert worker.run("build", *flags)[0] == 0
                assert int(worker.hits) > 0 and int(worker.misses) == 0
                warm = execute(js, "2\n")
                assert warm.count(changed) == 1 and warm != saved
                invoke(sdk, app, "clean")
                invoke(sdk, app, "build", *flags)
                assert execute(js, "2\n") == warm
            finally:
                helper.write_bytes(original)
            assert worker.run("build", *flags)[0] == 0
            assert execute(js, "2\n") == saved
        before = main.read_bytes()
        offset = sdk / "runtime/js/scalar-index.mjs"
        original_offset = offset.read_bytes()
        write(main, 'class App { run() { let s = "𠮷a"; console.log(s.substring(0, 1)); return 0.0; } }')
        try:
            invoke(sdk, app, "build", *flags)
            substring = execute(js, "𠮷\n")
            assert substring.count(original_offset) == 1 and original not in substring
            offset.unlink()
            reject(sdk, app, "missing JS implementation scalar-index", *flags)
            assert js.read_bytes() == substring
        finally:
            offset.write_bytes(original_offset)
            main.write_bytes(before)
        print(profile, "missing SDK implementation, unchanged output, hot swap, substring, recovery")


def browser(sdk, root):
    runpy.run_path(str(Path(__file__).with_name("test-http-policy.py")))["check"]()
    app = root / "browser"
    write(app / "naxus.toml", 'name="client"\nversion="1"\ntarget="js"\n')
    main = app / "src/main.nx"
    template = """import { HttpClient } from '@naxus/browser/http-client';
class App {
  constructor(private http: HttpClient) {}
  send(): void { let id = this.http.write("POST", "/save", "", this.done); }
  done(): void { console.log("callback"); }
  run() { %s return 0.0; }
}
"""
    # The same registration works for an SDK wrapper unrelated to HTTP.
    wrapper = sdk / "packages/@naxus/browser/forward.nx"
    assert not wrapper.exists()
    try:
        write(wrapper, """class Forward {
  private count: int;

  tick(n: int): int { this.count = this.count + 1; return n; }
  snapshot(value: int): int {
    let n = this.tick(value);
    let saved = n;
    n = n + 1;
    if (n == 1) { return -1; }
    return saved + this.count;
  }

  @JsRuntime(nxOnClick)
  listen(name: string, done: JsHandler): void {}
  register(name: string, done: JsHandler): void { this.listen(name, done); }
}
""")
        write(main, """import { Forward } from '@naxus/browser/forward';
class App {
  constructor(private bridge: Forward) {}
  clicked(): void { console.log("clicked"); }
  run() {
    this.bridge.register("button", this.clicked);
    console.log(this.bridge.snapshot(7));
    console.log(this.bridge.snapshot(0));
    console.log(this.bridge.snapshot(7));
    return 0.0;
  }
}
""")
        write(app / "click.mjs", """globalThis.HTMLElement = class {
  addEventListener(kind, fn) { if (kind === 'click') fn(); }
};
globalThis.document = {getElementById: name => name === 'button' ? new HTMLElement() : null};
await import(process.argv[2]);
""")
        for profile, flags in PROFILES:
            invoke(sdk, app, "build", *flags)
            js = app / "out" / profile / "main.mjs"
            code = js.read_bytes()
            assert b"nxHttp" not in code
            # A forwarding wrapper has no local copies of either parameter.
            assert re.search(rb"function m\d+\((\w+),(\w+)\) \{\s*nxOnClick\(\1,\2\);", code)
            assert subprocess.check_output(["node", app / "click.mjs", js], timeout=10) == b"clicked\n8\n-1\n10\n"
    finally:
        wrapper.unlink()
    # An SDK wrapper must retain the original signature and diagnostics.
    # A local type with the same spelling cannot receive a method reference.
    write(main, (template % "this.send();").replace("this.done);", "this.done());"))
    reject(sdk, app, "expected this.method with signature (): void")
    write(main, """class App {
  register(handler: JsHandler): void { console.log("unexpected"); }
  run() { return 0.0; }
}
""")
    reject(sdk, app, "unsupported parameter JsHandler")
    request = sdk / "runtime/js/nxHttpRequest.mjs"
    writer = sdk / "runtime/js/nxHttpWrite.mjs"
    retain = sdk / "runtime/js/nxHttpOpen.mjs"
    write(app / "src/amount.nx", "struct Amount { version: int; }")
    typed = ("import { Amount } from './amount.nx';\n" + template).replace('console.log("callback");', """
    let row = Json.decodeStrict<Amount>(this.http.body(1));
    if (Json.peekDecodeOk()) { console.log(row.version); }
    console.log(this.http.kind(1, 0, "version"));
    """)
    for profile, flags in PROFILES:
        js = app / "out" / profile / "main.mjs"
        read = 'let id = this.http.request("GET", "/load", "", this.done);'
        for probe in (template, typed):
            write(main, probe % read)
            invoke(sdk, app, "build", *flags)
            code = js.read_bytes()
            assert code.count(request.read_bytes()) == code.count(retain.read_bytes()) == 1
            assert writer.read_bytes() not in code and b"XSRF-TOKEN" not in code
            assert b"no-referrer" not in code
            for name in (b"nxHttpCount", b"nxHttpRow", b"nxHttpToken", b"nxJsonStrict"):
                assert code.count(b"function " + name + b"(") == int(probe == typed)
            if probe == typed:
                reader = re.search(rb"=nxJsonStrict\(.*?,(m[0-9]+)\);", code)[1]
                assert code.count(b"function " + reader + b"(") == code.count(b"=" + reader + b"(") == 1
                assert code.count(b'"fraction"') == 1
        for calls in ("this.send();", 'let id = this.http.request("GET", "/load", "", this.done); this.send();'):
            write(main, template % calls)
            invoke(sdk, app, "check")
            invoke(sdk, app, "build", *flags)
            code = js.read_bytes()
            assert code.count(request.read_bytes()) == code.count(writer.read_bytes()) == 1
            assert code.count(retain.read_bytes()) == 1
            for absent in (b"nxHttpText", b"nxHttpToken", b"nxHttpCount", b"nxJsonStrict", b"nxHttpRow", b"no-referrer"):
                assert absent not in code
            subprocess.run(["node", "--check", js], check=True, timeout=10)
        write(main, template % "this.send();")
        for helper in (request, writer, retain):
            original = helper.read_bytes()
            helper.unlink()
            try:
                reject(sdk, app, helper.stem, *flags)
                assert js.read_bytes() == code
                write(main, template % 'console.log("unused");')
                invoke(sdk, app, "check")
                invoke(sdk, app, "build", *flags)
                assert b"nxHttp" not in execute(js, "unused\n")
            finally:
                helper.write_bytes(original)
            write(main, template % "this.send();")
            invoke(sdk, app, "build", *flags)
            code = js.read_bytes()
            assert code.count(request.read_bytes()) == code.count(writer.read_bytes()) == 1
        table = sdk / "runtime/js/links.txt"
        saved = table.read_bytes()
        # A second hop belongs to the SDK, even when both paths converge.
        extra = sdk / "runtime/js/nxRandomUuid.mjs"
        transitive = sdk / "runtime/js/nxSessionRemove.mjs"
        assert extra.read_bytes() not in code and transitive.read_bytes() not in code
        try:
            edges = (b"nxHttpRequest nxRandomUuid\nnxHttpRequest nxHttpOpen\n"
                     b"nxHttpOpen nxRandomUuid\nnxRandomUuid nxSessionRemove\n")
            table.write_bytes(saved + edges)
            invoke(sdk, app, "build", *flags)
            revised = js.read_bytes()
            assert revised.count(request.read_bytes()) == revised.count(extra.read_bytes()) == 1
            assert revised.count(transitive.read_bytes()) == 1
            table.write_bytes(saved + edges + b"nxSessionRemove nxAbsent\n")
            reject(sdk, app, "missing JS implementation nxAbsent", *flags)
            assert js.read_bytes() == revised
            table.write_bytes(saved + b"nxHttpRequest nxAbsent\n")
            reject(sdk, app, "missing JS implementation nxAbsent", *flags)
            table.write_bytes(saved + b"nxHttpRequest ../native\n")
            reject(sdk, app, "invalid JS runtime dependencies", *flags)
            assert js.read_bytes() == revised
        finally:
            table.write_bytes(saved)
        invoke(sdk, app, "build", *flags)
        assert js.read_bytes() == code
        print(profile, "write only, shared transport, missing dependency, unreachable write, SDK edges")


def web(root, allowed, reverse=False):
    lib, facade, app, api = refs.workspace(root, reverse)
    refs.consumer(app, reverse)
    if allowed:
        for path in (lib / "src/main.nx", lib / "src/catalog.nx", lib / "src/ticket.nx", app / "src/ticket.nx"):
            text = path.read_text()
            assert text.count("@Available(") == 1
            write(path, text.replace("@Available(", "@Available(ApplicationKind.Web, "))
    text, sites = refs.program(reverse)
    source = "import { WebApplication } from '@naxus/app';\n" + text.replace("class App", "@WebApplication() class App")
    write(app / "src/main.nx", source)
    expected = "".join(refs.METHODS[call][2] + "\n" for field, call in sites) + "115\n"
    return lib, facade, app, api, expected


def target(app, kind):
    path = app / "naxus.toml"
    text = re.sub('^target=.*\n', '', path.read_text(), flags=re.M)
    write(path, f'target="{kind}"\n' + text)


def public(sdk, root):
    _, _, blocked, _, _ = web(root / "restricted", False)
    target(blocked, "js")
    for profile, flags in PROFILES:
        failure = reject(sdk, blocked, "@Available: unavailable dependency Web", *flags)
        assert "Web -> ./relay.nx/Relay" in failure and "native-only" not in failure, failure
    for reverse in (False, True):
        case = root / f"public-{int(reverse)}"
        lib, facade, app, api, expected = web(case, True, reverse)
        for profile, flags in PROFILES:
            out = case / ".naxus/out/shop" / profile
            for mod in (lib, facade):
                invoke(sdk, mod, "build", *flags)
            for kind in ("native", "js", "native", "js"):
                target(app, kind)
                invoke(sdk, app, "check")
                invoke(sdk, app, "build", *flags)
                product = out / ("shop" if kind == "native" else "main.mjs")
                data = execute(product, expected)
                if kind == "js":
                    # Root + re-export share all three methods. Local has the
                    # same spelling and a separate implementation. Relay adds one.
                    assert len(re.findall(rb"^function m\d+\(", data, re.M)) == 7, data
                    assert all(x not in data for x in (b"nxunit_", b".nxi", b"@naxus/", b"nxHttp", b"nxlib_"))
            invoke(sdk, app, "clean")
            invoke(sdk, app, "build", *flags)
            assert execute(product, expected) == data
        # Real approved release, installed without sources. The definition
        # permits Web. Its Native object cannot supply a JS implementation.
        installed, definition = refs.overloads["native"](sdk, root / f"registry-{int(reverse)}", lib, api)
        assert "@Available(Web, Api, Cli)" in definition.read_text()
        # Use exactly the same Web consumer, including its local Ticket.
        shutil.copytree(app / "src", installed / "src")
        for profile, flags in PROFILES:
            target(installed, "native")
            invoke(sdk, installed, "build", *flags)
            native = installed / "out" / profile / "shop"
            saved = execute(native, expected)
            target(installed, "js")
            failure = reject(sdk, installed, "native-only package", *flags)
            assert "unavailable dependency" not in failure and not native.with_name("main.mjs").exists()
            assert native.read_bytes() == saved
        print("Web restrictions, direct and re-exported Reader, local homonym, Native-only distribution", reverse)


def switches(sdk, root):
    # Only the long-lived compiler retains syntax. Compare every step
    # with a fresh process after cleaning exactly the app output.
    app = root / "shop"
    write(root / "naxus.workspace.toml", '[packages]\nshop="shop"\nleft="left"\nright="right"\nleaf="leaf"\nidle="idle"\n')
    idle = root / "idle/naxus.toml"
    unused = 'name="idle"\nversion="1"\n'
    write(idle, unused)
    for name in ("left", "right"):
        write(root / name / "naxus.toml",
              f'name="{name}"\nversion="1"\n[dependencies]\ninside="workspace:leaf"\n')
        write(root / name / "src/item.nx", """import { Label } from 'inside/label';
class Item {
  constructor(private label: Label) {}
  text(): string { return this.label.text(); }
}
""")
    write(app / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\nleft="workspace:left"\n'
          'right="workspace:right"\nleaf="workspace:leaf"\n')
    leaf = root / "leaf"
    # A single ordinary module imports a standard API. Only this private SDK
    # knows how the two implementations are laid out.
    write(leaf / "naxus.toml", 'name="leaf"\nversion="1"\n')
    write(leaf / "src/label.nx", """import { Backend } from '@naxus/platformtest/backend';
class Label {
  constructor(private backend: Backend) {}
  text(): string { return this.backend.text(); }
  unused(): string { return this.backend.unused(); }
}
""")
    impl = sdk / "packages/@naxus/platformtest"
    write(impl / "naxus.toml", 'name="platformtest"\nversion="1"\ntype="module"\n'
          '[target.native]\nsrc="server"\n[target.js]\nsrc="browser"\n')
    template = """import { Item as A } from 'left/item';
import { Item as B } from 'right/item';
import { Label as C } from 'leaf/label';
class App {
  constructor(private a: A, private b: B, private c: C) {}
  hidden(): string { return this.c.unused(); }
  run() { %s return 0.0; }
}
"""
    main = app / "src/main.nx"
    source = 'class Backend { text(): string { return "%s"; } unused(): string { return "PRIVATE_UNUSED"; } }'
    write(impl / "server/backend.nx", source % "SERVER_ONLY")
    browser = impl / "browser/backend.nx"
    write(browser, source % "JS_FIRST")
    used = 'console.log(this.a.text()); console.log(this.b.text()); console.log(this.c.text());'
    write(main, template % used)
    for profile, flags in PROFILES:
        worker = refs.nav["Session"](sdk, "--reuse", "--cli", cwd=app)
        js = root / ".naxus/out/shop" / profile / "main.mjs"

        def compare(expected, count, previous=None):
            status, output = worker.run("build", *flags)
            assert status == 0, output
            if previous is not None:
                assert js.with_name("shop").read_bytes() == previous
            warm = execute(js, expected)
            assert warm.count(b"JS_") == count and b"SERVER_ONLY" not in warm and b"PRIVATE_UNUSED" not in warm, warm
            invoke(sdk, app, "clean")
            invoke(sdk, app, "build", *flags)
            assert warm == execute(js, expected)
            return warm

        try:
            target(app, "js")
            write(browser, source % "JS_FIRST")
            compare("JS_FIRST\n" * 3, 1)
            compare("JS_FIRST\n" * 3, 1)
            assert int(worker.hits) > 0 and int(worker.misses) == 0
            target(app, "native")
            invoke(sdk, app, "build", *flags)
            native = js.with_name("shop")
            saved = execute(native, "SERVER_ONLY\n" * 3)
            write(browser, source % "JS_SECOND")
            target(app, "js")
            compare("JS_SECOND\n" * 3, 1, saved)
            assert int(worker.hits) > 0 and int(worker.misses) > 0
            write(main, template % 'console.log("idle");')
            prior = compare("idle\n", 0)
            manifest = app / "naxus.toml"
            initial = manifest.read_text()
            write(manifest, initial + 'idle="workspace:idle"\n')
            assert compare("idle\n", 0) == prior
            write(idle, unused + '[dependencies]\nmissing="workspace:absent"\n')
            status, error = worker.run("build", *flags)
            assert status == 1 and b"missing workspace member" in error and b"#absent" in error, error
            assert js.read_bytes() == prior
            invoke(sdk, app, "clean")
            assert reject(sdk, app, "missing workspace member", *flags) == error.decode().strip()
            assert not js.exists()
            write(idle, unused)
            assert compare("idle\n", 0) == prior
            write(manifest, initial)
            assert compare("idle\n", 0) == prior
            write(main, template % used)
            browser.unlink()
            code, message = worker.run("build", *flags)
            assert code == 1 and b"NX2613" in message and js.read_bytes() == prior, message
            invoke(sdk, app, "clean")
            assert reject(sdk, app, "NX2613", *flags) == message.decode().strip()
            assert not js.exists()
            write(browser, source % "JS_RESTORED")
            compare("JS_RESTORED\n" * 3, 1)
            print(profile, "three paths, unused, edits, deletion, diagnostic and recovery")
        finally:
            worker.close()


def verify(seed):
    with TemporaryDirectory(prefix="js-plan-") as tmp:
        root = Path(tmp).resolve()
        sdk = shutil.copytree(seed, root / "sdk")
        runtime(sdk, root)
        browser(sdk, root)
        public(sdk, root)
        switches(sdk, root / "switches")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    os.environ.pop("NAXUS_SDK", None)
    verify(Path(sys.argv[1]).resolve())
