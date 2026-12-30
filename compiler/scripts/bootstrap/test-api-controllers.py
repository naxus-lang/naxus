"""Verify automatic API controller registration and incremental diagnostics."""
import argparse
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
import runpy
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep

WEB = runpy.run_path(str(Path(__file__).with_name("test-web-screens.py")))
run, write = WEB["run"], WEB["write"]

APP = """import { ApiApplication } from '@naxus/app';
import { HttpServer } from '@naxus/http';
@ApiApplication()
class App {
  constructor(private server: HttpServer) {}
  run() { return this.server.listen(PORT); }
}
"""
ITEMS = """import { Controller, Get } from '@naxus/http';
@Controller("/api")
class Items {
  @Get("/items")
  list() { return Http.ok("items"); }
}
"""
EXTRA = """import { Controller as Endpoint, Post } from '@naxus/http';
@Endpoint("")
class Extra {
  @Post("/api/items")
  save() { return Http.ok("saved"); }
}
"""


def fixture(app, port):
    src = app / "src"
    write(app / "naxus.toml", WEB["MANIFEST"])
    write(src / "main.nx", APP.replace("PORT", str(port)))
    write(src / "features/items.nx", ITEMS)
    write(src / "ignore.test.nx", ITEMS)
    write(src / "ignore.spec.nx", ITEMS)
    write(src / "nested/naxus.toml", 'name="nested"\nversion="1"\n')
    write(src / "nested/items.nx", ITEMS.replace("Items", "Nested"))
    hidden = ITEMS.replace("Items", "Hidden").replace('"/items"', '"/hidden"')
    write(src / "nested/hidden.nx", hidden)
    write(app / ".naxus/ignore.nx", ITEMS)
    write(app / "out/ignore.nx", ITEMS)
    write(src / "unrelated.nx", '// @Controller("ignore")\nclass Unrelated {}')
    return src


def live(binary, port):
    proc = subprocess.Popen([binary], cwd=binary.parent, stdout=subprocess.PIPE, text=True)
    try:
        for verb, path, status, body in [
            ("GET", "/api/items", 200, b"items"),
            ("POST", "/api/items", 200, b"saved"),
            ("GET", "/api/hidden", 404, None),
        ]:
            deadline = monotonic() + 6
            while True:
                conn = HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.request(verb, path)
                    response = conn.getresponse()
                    data = response.read()
                    assert response.status == status and (body is None or data == body), (verb, path, status, response.status, data)
                    break
                except ConnectionRefusedError:
                    if proc.poll() is not None or monotonic() >= deadline:
                        raise
                    sleep(.02)
                finally:
                    conn.close()
    finally:
        proc.terminate()
        try:
            output, _ = proc.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
    assert proc.returncode == 0, (proc.returncode, output)
    return output


def exercise(sdk, app, mode, listen):
    port = 19080
    if listen:
        with socket.socket() as local:
            local.bind(("127.0.0.1", 0))
            port = local.getsockname()[1]
    src = fixture(app, port)
    extra = src / "other/extra.nx"
    binary = app / "out" / mode / "demo"
    flags = ["--release"] if mode == "release" else []

    def build():
        run(sdk, app, "build", *flags)
        return sha256(binary.read_bytes()).hexdigest()

    run(sdk, app, "check")
    items = src / "features/items.nx"
    items.unlink()
    empty = build()
    write(items, ITEMS)
    first = build()
    # The simple listener requires no startup object or lifecycle handlers.
    # Both the compiler entry and CLI must still consume the controller table.
    direct = app.parent / ("direct-" + mode)
    subprocess.run([sdk / "bin/naxus-compiler", "build", src / "main.nx", sdk, direct, *flags],
                   cwd=app, check=True, capture_output=True, text=True, timeout=30)
    ir = (direct / "main.ll").read_text()
    assert "@nx_web_serve(" in ir and "@.api.listen(" not in ir, (
        mode, len(ir), ir.find("@nx_web_serve("), ir.find("@.api.listen("), ir[-300:])
    assert empty != first
    items.unlink()
    assert build() == empty
    write(items, ITEMS)
    assert build() == first
    write(extra, EXTRA)
    both = build()
    assert first != both
    if listen:
        live(binary, port)
    write(extra, EXTRA.replace("Post", "Get"))
    reason = "duplicate HTTP route GET /api/items"
    message = run(sdk, app, "check", error=reason)
    assert run(sdk, app, "build", *flags, error=reason) == message
    assert str(extra) in message and str(src / "features/items.nx") in message, message
    assert "previous HTTP route GET /api/items" in message
    write(extra, EXTRA)
    assert build() == both
    extra.unlink()
    assert build() == first
    main = src / "main.nx"
    plain = main.read_text()
    write(main, "import { Items } from './features/items.nx';\n" + plain)
    run(sdk, app, "check")
    build()
    write(extra, EXTRA)
    write(main, plain.replace(f"return this.server.listen({port});",
                              f"let port: int = {port}; return this.server.listen(port);"))
    build()
    if listen:
        live(binary, port)
    # A renamed DTO field must keep the same file, line and reason for a
    # literal listener and the general startup path. Check warm recovery too.
    dto = items.with_name("failure.nx")
    write(dto, "struct Failure { code: string; }")
    broken = ("import { Failure } from './failure.nx';\n" +
              ITEMS.replace('return Http.ok("items");',
                            'let error = new Failure { removed: "lost" }; return Http.ok("items");'))
    write(items, broken)
    row, line = next((n, text) for n, text in enumerate(broken.splitlines(), 1) if "let error" in text)
    reason = "unsupported provider statement error"
    for entry in (main.read_text(), plain):
        write(main, entry)
        message = run(sdk, app, "check", error=reason)
        assert f"{items}\n{row}\n{line.index('error') + 1}\n{reason}" in message, message
        assert run(sdk, app, "build", *flags, error=reason) == message
    write(items, ITEMS)
    dto.unlink()
    assert build() == both
    write(main, plain)
    write(extra, "import { DesktopHost } from '@naxus/desktop/desktop-host';\n" +
          EXTRA.replace("class Extra {", "class Extra { constructor(private ui: DesktopHost) {}"))
    reason = "unavailable dependency Api"
    message = run(sdk, app, "check", error=reason)
    assert run(sdk, app, "build", *flags, error=reason) == message
    assert str(extra) in message and "DesktopHost" in message, message
    print(mode, "API controller discovery, exclusions, edits, both route locations and injection checks passed")


def startup(sdk, app, mode, listen):
    """Exercise the real entry twice, with and without a helper around listen."""
    src = fixture(app, 0)
    write(src / "other/extra.nx", EXTRA)
    binary = app / "out" / mode / "demo"
    flags = ["--release"] if mode == "release" else []
    config = """import { Lifecycle } from '@naxus/di/lifecycle';

@Lifecycle()
class Config {
  open(): void { console.log("open"); }
  validate(): boolean { console.log("validate"); return VALID; }
  close(): void { console.log("close"); }
}
"""
    header = """import { ApiApplication } from '@naxus/app';
import { HttpServer, HttpOptions } from '@naxus/http';
import { Config } from './config.nx';

@ApiApplication()
class App {
  constructor(private server: HttpServer, private options: HttpOptions, private config: Config) {}
"""
    statements = """    if (this.config.validate() == false) { return 1.0; }
    console.log("Starting server");
    this.options.bind("127.0.0.1");
    return this.server.listen(PORT);
"""
    for indirect in (False, True):
        port = 0
        if listen:
            with socket.socket() as local:
                local.bind(("127.0.0.1", 0))
                port = local.getsockname()[1]
        methods = "  run() {\n"
        if indirect:
            methods += "    return this.start();\n  }\n  start(): double {\n"
        write(src / "main.nx", header + methods + statements.replace("PORT", str(port)) + "  }\n}\n")
        for valid in (False, True):
            write(src / "config.nx", config.replace("VALID", str(valid).lower()))
            run(sdk, app, "check")
            run(sdk, app, "build", *flags)
            expected = ["open", "validate"]
            if valid:
                expected.append("Starting server")
            expected.append("close")
            if valid and listen:
                output = live(binary, port)
            else:
                result = subprocess.run([binary], cwd=app, capture_output=True, text=True, timeout=5)
                assert result.returncode == 1, result
                output = result.stdout
            assert output.splitlines() == expected, (mode, indirect, valid, output, expected)
    print(mode, "API direct and delegated startup, early return and lifecycle cleanup passed")


def explicit_entry(sdk, app):
    # The manifest belongs to the enclosing project. Each explicit example
    # has its own entry and must not acquire the others' controller tables.
    write(app / "naxus.toml", WEB["MANIFEST"])
    write(app / "src/main.nx", "class App { run() { return 0.0; } }")
    root = app / "examples/selected"
    main = root / "main.nx"
    write(main, APP.replace("PORT", "19080"))
    write(root / "features/items.nx", ITEMS)
    for sibling in ("other", "another"):
        write(app / "examples" / sibling / "items.nx", ITEMS)
    run(sdk, app, "check", main)
    output = app / "selected.ll"
    command = [sdk / "bin/naxus-compiler", "compile", main, "-o", output]
    result = subprocess.run(command, cwd=app, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "@nx_web_serve(" in output.read_text(), result
    output.unlink()
    write(root / "extra.nx", EXTRA.replace("Post", "Get"))
    reason = "duplicate HTTP route GET /api/items"
    run(sdk, app, "check", main, error=reason)
    result = subprocess.run(command, cwd=app, capture_output=True, text=True, timeout=30)
    assert result.returncode == 1 and reason in result.stdout + result.stderr and not output.exists(), result

    # A real package entry in src/ still owns controllers at package level.
    packaged = app.parent / "packaged"
    source = fixture(packaged, 19081)
    write(packaged / "extra.nx", EXTRA.replace("Post", "Get"))
    run(sdk, packaged, "check", error=reason)
    run(sdk, packaged, "check", source / "main.nx", error=reason)
    print("Explicit example isolated from siblings and package-wide duplicate routes preserved")


def entry_checks(sdk, app):
    import shutil
    src = app / "src"
    source = src / "main.nx"
    write(app / "naxus.toml", WEB["MANIFEST"])
    for role, service, package in (("Web", "WebServer", "web"), ("Api", "HttpServer", "http"),
                                    ("Desktop", "DesktopHost", "desktop/desktop-host")):
        header = f"import {{ {service} }} from '@naxus/{package}';\n"
        write(src / "startup.nx", header +
              "class Startup { constructor(private service: " + service + ") {} }")
        for active in ("Cli", "Web", "Api", "Desktop"):
            if active == role:
                continue
            decorator = "" if active == "Cli" else f"@{active}Application() "
            module = "" if not decorator else f"import {{ {active}Application }} from '@naxus/app';\n"
            for dep, dep_import in [(service, header), ("Startup", "import { Startup } from './startup.nx';\n")]:
                text = module + dep_import + decorator + "class App { constructor(private dep: " + dep
                write(source, text + ") {} run() { return 0.0; } }")
                path = active + (" -> ./startup.nx/Startup" if dep == "Startup" else "")
                reason = "unavailable dependency " + path + f" -> @naxus/{package}/{service}"
                diagnostic = run(sdk, app, "check", error=reason)
                assert run(sdk, app, "build", error=reason) == diagnostic
                assert f"requires @{role}Application" in diagnostic and str(source) in diagnostic, diagnostic
    plain = "class App { run() { return 0.0; } }"
    for retired, reason in [
        ("@Application()", "unsupported application decorator @Application"),
        ("import { Module } from '@naxus/app'; @Module({ imports: [] })", "unknown module option imports"),
        ("import { Module } from '@naxus/app'; @Module({ providers: [] })", "unknown module option providers"),
    ]:
        write(source, retired + " " + plain)
        diagnostic = run(sdk, app, "check", error=reason)
        assert run(sdk, app, "build", error=reason) == diagnostic and str(source) in diagnostic
    write(source, "import { ApiApplication as Application } from '@naxus/app'; @Application() " + plain)
    run(sdk, app, "check")
    write(source, plain)
    run(sdk, app, "build")
    http = app.parent / "http"
    shutil.copytree(Path(__file__).resolve().parents[2] / "examples/http", http,
                    ignore=shutil.ignore_patterns("out", ".naxus"))
    write(http / "naxus.toml", WEB["MANIFEST"])
    run(sdk, http, "check")
    run(sdk, http, "build")
    print("Direct and transitive host injection, obsolete entry decorators, CLI and Http.serve passed")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("--listen", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        explicit_entry(args.sdk.resolve(), Path(temp).resolve() / "explicit")
        entry_checks(args.sdk.resolve(), Path(temp).resolve() / "entries")
        for mode in ("debug", "release"):
            exercise(args.sdk.resolve(), Path(temp).resolve() / mode, mode, args.listen)
            startup(args.sdk.resolve(), Path(temp).resolve() / ("startup-" + mode), mode, args.listen)
