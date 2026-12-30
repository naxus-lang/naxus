"""Exercise public import resolution with the built SDK and a local mirror."""
from pathlib import Path
from publication_fixture import approve
from tempfile import TemporaryDirectory
import shutil
import subprocess
import sys


def run(project, *args, error=None, toolchain=None):
    result = subprocess.run([(toolchain or sdk) / "bin/naxus", *args], cwd=project, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    assert result.returncode == (1 if error else 0), (project, args, result)
    if error:
        assert error in result.stdout, (error, result)
    return result.stdout.strip()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")


def consumer(app, name, registry=None):
    write(app / "naxus.toml", f'name="shop"\nversion="1"\n[dependencies]\nbooks="{name}"')
    write(app / "src/main.nx", use)
    if not name.startswith("workspace:"):
        run(app, "install", "--registry" if registry else "--from", str(registry or root / "mirror"))
    for args in (["check"], ["run"], ["run", "--release"]):
        output = run(app, *args)
        if args[0] == "run":
            assert output == "42", output
    for spec, expected in [
        ("import { Helper } from 'books/catalog';", "unknown export"),
        ("import { BookService } from 'books';", "unknown export"),
        ("import { Helper } from 'books/internal/helper';", "unknown export"),
        ("import * from 'books/internal';", "external wildcard"),
        ("import { Application } from '@naxus/app';", "unknown export"),
        ("import { HttpResponses } from '@naxus/http';", "unknown export"),
    ]:
        write(app / "src/main.nx", spec + " class App { run() { return 0.0; } }")
        message = run(app, "check", error=expected)
        location = message.splitlines()
        assert location[0].endswith("/src/main.nx") and location[1] == "1" and int(location[2]) > 0, message
    manifest = app / "naxus.toml"
    normal = manifest.read_text()
    manifest.write_text(normal.replace("[dependencies]", "[dev-dependencies]"))
    if not name.startswith("workspace:"):
        run(app, "install", "--registry" if registry else "--from", str(registry or root / "mirror"))
    write(app / "src/main.nx", use)
    for args in [["check"], ["build", "--release"]]:
        run(app, *args, error="undeclared dependency")
    write(app / "src/main.nx", "class App { run() { return 0.0; } }")
    write(app / "src/books.test.nx", """import { Test, Expect } from '@naxus/test';
import { BookService as Books } from 'books/catalog';
class BooksTest {
  constructor(private books: Books) {}
  @Test("development dependency") reads() { Expect.equal(this.books.value(), 42); }
}""")
    assert "1 passed" in run(app, "test")
    test = app / "src/books.test.nx"
    original = test.read_text()
    for spec in ["books/internal/helper", "books/catalog"]:
        test.write_text(original.replace("BookService as Books", "Helper as Books").replace("books/catalog", spec))
        run(app, "test", error="unknown export")
    test.write_text(original.replace("import { BookService as Books } from 'books/catalog';",
                                     "import * from 'books/internal';"))
    run(app, "test", error="external wildcard")
    test.write_text(original)
    manifest.write_text(normal)
    write(app / "src/main.nx", use)


use = """import { BookService as Books } from 'books/catalog';
import { Get, Post } from '@naxus/http';
class App {
  constructor(private books: Books) {}
  run() { console.log(this.books.value()); return 0.0; }
}"""
entry = """import { Module } from '@naxus/app';
import { CatalogModule } from './catalog-module.nx';
@Module({ exports: [CatalogModule] })
class BooksModule {}"""
catalog = """import { Module } from '@naxus/app';
import { BookService as Service } from './internal/book-service.nx';
@Module({ path: "catalog", exports: [Service] })
class CatalogModule {}"""
service = """import { Helper } from '../internal/helper.nx';
import { Available, ApplicationKind } from '@naxus/platform';
@Available(ApplicationKind.Cli)
class BookService {
  constructor(private helper: Helper) {}
  value(): int { return this.helper.value(); }
}"""


def library(lib, version, folder):
    write(lib / "naxus.toml", f'name="books"\nversion="{version}"')
    write(lib / "src/main.nx", entry)
    write(lib / "src/catalog-module.nx", catalog.replace("./internal/", f"./{folder}/"))
    write(lib / f"src/{folder}/book-service.nx", service)
    write(lib / "src/internal/helper.nx", "class Helper { value(): int { return 42; } }")


def optional_fields(ws):
    write(ws / "naxus.workspace.toml", '[packages]\nrecords="lib"\nconsumer="consumer"')
    write(ws / "lib/naxus.toml", 'name="records"\nversion="1.0.0"')
    write(ws / "lib/src/main.nx", """import { Module } from '@naxus/app';
import { Options } from './options.nx';
@Module({ exports: [Options] }) class Records {}""")
    record = ws / "lib/src/options.nx"
    write(record, "struct Options { name: string; width?: int; active?: boolean; note?: string; }")
    write(ws / "consumer/naxus.toml", 'name="consumer"\nversion="1"\n[dependencies]\nrecords="workspace:records"')
    write(ws / "consumer/main.nx", """import { Options } from 'records';
class App {
  run() {
    let options: Options = { name: "test", active: false, note: "" };
    if (options.width != null) { return 1.0; }
    if (options.active == null) { return 2.0; }
    if (options.active) { return 3.0; }
    if (options.note == null) { return 4.0; }
    console.log(options.name);
    return 0.0;
  }
}""")
    run(ws, "--package", "records", "check")
    for flags, profile in (([], "debug"), (["--release"], "release")):
        run(ws, "--package", "records", "build", *flags)
        definition = ws / f".naxus/out/records/{profile}/records.nxi"
        api = definition.read_text()
        for line in ("name: string;", "width?: int;", "active?: boolean;", "note?: string;"):
            assert api.count(line) == 1, api
        assert run(ws, "--package", "consumer", "run", *flags) == "test"
    write(record, record.read_text().replace("width?:", "width:"))
    run(ws, "--package", "consumer", "check", error="missing")
    print("optional public fields, source workspace and stale signature rejection passed")


def object_parameter(lib):
    write(lib / "naxus.toml", 'name="coordinates"\nversion="1.0.0"')
    write(lib / "src/main.nx", """import { Module } from '@naxus/app';
import { Cursor } from './cursor.nx';
import { Offset } from './offset.nx';
@Module({ exports: [Cursor, Offset] }) class Coordinates {}""")
    write(lib / "src/cursor.nx", "object Cursor { private pos: int; read(): int { return this.pos; } }")
    source = """import { Cursor } from './cursor.nx';
class Offset {
  value(n: int): int { return n; }
  value(cursor: Cursor): int { return cursor.read(); }
}"""
    write(lib / "src/offset.nx", source)
    run(lib, "check")
    write(lib / "src/offset.nx", source.replace("cursor.read()", "missing"))
    run(lib, "check", error="undefined variable missing")
    write(lib / "src/offset.nx", source)
    run(lib, "check")
    print("exported object parameter, overload and diagnostic recovery passed")


def scalar_methods(registry):
    lib = root / "maths"
    write(lib / "naxus.toml", 'name="maths"\nversion="1.0.0"')
    write(lib / "src/main.nx", """import { Module } from '@naxus/app';
import { Calc } from './calc.nx';
@Module({ exports: [Calc] }) class Maths {}""")
    write(lib / "src/calc.nx", """class Calc {
  add(a: int, b: int): int { return a + b; }
  add(a: double, b: double): double { return a + b; }
  choose(test: boolean, n: int): int { if (test) { return n; } return 0; }
}""")
    (registry / "maths").mkdir()
    run(lib, "build", "--release")
    run(lib, *approve(lib, str(registry)))
    app = root / "calculator"
    write(app / "naxus.toml", 'name="demo"\nversion="1"\n[dependencies]\nmaths="1"')
    source = """import { Calc } from 'maths';
class App {
  constructor(private calc: Calc) {}
  run() {
    console.log(this.calc.add(1, 2));
    console.log(this.calc.add(1.5, 2.5));
    console.log(this.calc.choose(true, 42));
    return 0.0;
  }
}"""
    write(app / "src/main.nx", source)
    run(app, "install", "--registry", str(registry))
    assert not (app / ".naxus/packages/maths/1.0.0/src").exists()
    assert run(app, "run", "--release") == "3\n4\n42"
    write(app / "src/main.nx", source.replace("choose(true", "choose(1"))
    run(app, "check", error="引数 `test` の型が合いません")


def official_changes(app):
    # Keep the compiler fixed while changing only the official package.
    copy = app.parent / "test-sdk"
    shutil.copytree(sdk, copy)
    folder = copy / "packages/@naxus/http"
    entry = folder / "main.nx"
    baseline = entry.read_text()
    write(app / "naxus.toml", 'name="probe"\nversion="1"')
    write(app / "src/main.nx", """import { Example } from '@naxus/http';
class App {
  constructor(private api: Example) {}
  run() { console.log(this.api.value()); return 0.0; }
}""")
    run(app, "check", error="unknown export", toolchain=copy)
    first = folder / "example.nx"
    write(first, "class Example { value(): int { return 42; } }")
    exported = ("import { Example } from './example.nx';\n"
                + baseline.replace("exports: [", "exports: [Example, "))
    write(entry, exported)
    assert run(app, "run", toolchain=copy) == "42"
    target = folder / "nested/example.nx"
    target.parent.mkdir()
    first.rename(target)
    write(entry, exported.replace("./example.nx", "./nested/example.nx"))
    assert run(app, "run", toolchain=copy) == "42"
    write(entry, baseline)
    run(app, "check", error="unknown export", toolchain=copy)


    author = app.parent / "sdk-moves"
    write(author / "naxus.toml", 'name="moves"\nversion="1.0.0"')
    module = """import { Module } from '@naxus/app';
import { Thing } from './thing.nx';
@Module({ exports: [Thing] }) class Moves {}"""
    limited = """import { Available, ApplicationKind } from '@naxus/platform';
@Available(ApplicationKind.Api) class Thing { value(): int { return 42; } }"""
    write(author / "src/main.nx", module)
    write(author / "src/thing.nx", limited)
    run(author, "build", toolchain=copy)
    output = author / "out/debug/moves.nxi"
    expected = output.read_text()
    assert "@Available(Api)" in expected
    for package, filename in (("app", "module"), ("platform", "available"),
                              ("platform", "application-kind"), ("app", "api-application")):
        base = copy / "packages/@naxus" / package
        (base / "nested").mkdir(exist_ok=True)
        file = filename + ".nx"
        (base / file).rename(base / "nested" / file)
        main = base / "main.nx"
        write(main, main.read_text().replace("./" + file, "./nested/" + file))
        run(author, "build", toolchain=copy)
        assert output.read_text() == expected
        write(app / "src/thing.nx", limited)
        use = """import { Thing } from './thing.nx';
class App { constructor(private thing: Thing) {} run() { console.log(this.thing.value()); return 0.0; } }"""
        write(app / "src/main.nx", use)
        run(app, "check", error="unavailable dependency Cli", toolchain=copy)
        write(app / "src/main.nx", "import { ApiApplication } from '@naxus/app';\n" +
              use.replace("class App", "@ApiApplication() class App"))
        assert run(app, "run", toolchain=copy) == "42"
    write(author / "src/module.nx", "@decorator() class Module {}")
    write(author / "src/main.nx", module.replace("@naxus/app", "./module.nx"))
    run(author, "check", error="expected standard Module import", toolchain=copy)
    write(author / "src/main.nx", module)
    write(author / "src/application-kind.nx", "enum ApplicationKind { Api; }")
    write(author / "src/thing.nx", "import { ApplicationKind } from './application-kind.nx';\n"
          + limited.replace("Available, ApplicationKind", "Available"))
    run(author, "check", error="expected standard ApplicationKind", toolchain=copy)
    write(author / "src/available.nx", "@decorator() class Available {}")
    write(author / "src/thing.nx", "import { Available } from './available.nx';\n"
          + limited.replace("Available, ApplicationKind", "ApplicationKind"))
    run(author, "check", error="missing public implementation", toolchain=copy)


def author_checks(lib):
    # The selected declaration is identical. Change only spelling and packaging.
    write(lib / "naxus.toml", 'name="author"\nversion="1.0.0"\n[paths]\n"@app"="src"')
    write(lib / "src/label.nx", "@decorator() class Label {}")
    path = lib / "src/bad.nx"
    for spec in ("./bad.nx", "@app/bad"):
        write(lib / "src/main.nx", f"""import {{ Module }} from '@naxus/app';
import {{ Bad }} from '{spec}';
@Module({{ exports: [Bad] }}) class Author {{}}""")
        for extra in ("", "import { Get } from '@naxus/http';\n"):
            for body, error in (
                ('class Bad { value(): int { return "text"; } }', "expected int result"),
                ("import { Label } from './label.nx';\n@Label() class Bad { value(): int { return 42; } }",
                 "missing public implementation Bad.value"),
                ("class Bad { value(): int { return 42; } }", None),
            ):
                write(path, extra + body)
                for cmd in ("check", "build"):
                    run(lib, cmd, error=error)
            definition = lib / "out/debug/author.nxi"
            assert "value(): int" in definition.read_text()
            inputs = definition.with_suffix(".nxi.inputs").read_text()
            assert ("naxus-native-v4" in inputs) == (not extra), (spec, extra, inputs)

    write(lib / "src/main.nx", """import { Module } from '@naxus/app';
import { Bad } from '@app/bad';
@Module({ exports: [Bad] }) class Author {}""")
    # Interceptor bodies must be checked even with no consumer to inject them.
    for result, error in (('"text"', "expected double result"), ("2.0", None)):
        write(path, """import { Interceptor } from '@naxus/di/interceptor';
import { IoError } from '@naxus/io/io-error';
@Interceptor() class Bad {
  error(e: IoError): double {
    console.log(e.operation);
    console.log(e.path);
    return RESULT;
  }
}""".replace("RESULT", result))
        for cmd in ("check", "build"):
            run(lib, cmd, error=error)

    # A local alias does not make an out-of-tree source a dependency.
    write(lib / "naxus.toml", 'name="author"\nversion="1.0.0"\n[paths]\n"@app"="../outside"')
    outside = lib.parent / "outside/bad.nx"
    write(outside, 'class Bad { value(): int { return "text"; } }')
    for cmd in ("check", "build"):
        run(lib, cmd, error="expected int result")
    write(outside, "class Bad { value(): int { return 42; } }")
    run(lib, "build", error="cannot package input outside project")


def build_inputs(registry):
    for name, folder in (("flat", ""), ("mixed", ""), ("standard", "src")):
        lib = root / name
        (registry / name).mkdir()
        write(lib / "naxus.toml", f'name="{name}"\nversion="1.0.0"')
        write(lib / folder / "main.nx", """import { Module } from '@naxus/app';
import { Bad } from './bad.nx';
@Module({ exports: [Bad] }) class Library {}""")
        path = lib / folder / "bad.nx"
        source = "class Bad { value(): int { return 42; } }"
        if name == "mixed":
            write(lib / "src/helper.nx", "class Helper { amount(): int { return 40; } }")
            source = """import { Helper } from './src/helper.nx';
class Bad { constructor(private helper: Helper) {} value(): int { return this.helper.amount() + 2; } }"""
        write(path, source)
        run(lib, "build")
        inventory = lib / "out/debug" / (name + ".nxi.sources")
        inventory.unlink()
        write(path, 'class Bad { value(): int { return "text"; } }')
        run(lib, *approve(lib, registry), error="expected int result")
        assert not (registry / name / "1.0.0").exists()
        write(path, source.replace("2;", "3;"))
        # No explicit rebuild, and the previous inventory is still missing.
        run(lib, *approve(lib, registry))
        assert not inventory.exists()
        assert not (registry / name / "1.0.0" / (name + ".nxi.sources")).exists()
        app = root / (name + "-client")
        write(app / "naxus.toml", f'name="client"\nversion="1"\n[dependencies]\n{name}="1"')
        write(app / "src/main.nx", f"import {{ Bad }} from '{name}';\n"
              "class App { constructor(private bad: Bad) {} run() { console.log(this.bad.value()); return 0.0; } }")
        run(app, "install", "--registry", registry)
        for flags in ([], ["--release"]):
            assert run(app, "run", *flags) == "43"


def method_limits(registry):
    ws = root / "limits"
    lib = ws / "tickets"
    write(ws / "naxus.workspace.toml", '[packages]\ntickets="tickets"\nshop="shop"')
    write(lib / "naxus.toml", 'name="tickets"\nversion="1.0.0"')
    write(lib / "src/main.nx", """import { Module } from '@naxus/app';
import { Reader } from './reader.nx';
@Module({ exports: [Reader] }) class Tickets {}""")
    write(lib / "src/ticket.nx", """import { Available, ApplicationKind } from '@naxus/platform';
@Available(ApplicationKind.Api) struct Ticket { value: int; }""")
    write(lib / "src/reader.nx", """import { Ticket } from './ticket.nx';
import { Available, ApplicationKind } from '@naxus/platform';
@Available(ApplicationKind.Api)
class Reader {
  read(n: int): int { return n; }
  read(s: string): int { let t = new Ticket { value: 99 }; return t.value; }
  make(): int { return this.read("ticket"); }
}""")
    write(ws / "shop/naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\ntickets="workspace:tickets"')
    (registry / "tickets").mkdir()
    run(lib, "build")
    run(lib, *approve(lib, registry))
    api = (registry / "tickets/1.0.0/tickets.nxi").read_text()
    assert "Ticket {" not in api and api.count("// @Available(Api)") == 2, api
    for app, dep in ((ws / "shop", "workspace:tickets"), (root / "shipped", "1")):
        write(app / "naxus.toml", f'name="shop"\nversion="1"\n[dependencies]\ntickets="{dep}"')
        main = app / "src/main.nx"
        source = """import { Reader } from 'tickets';
class App { constructor(private reader: Reader) {} run() { console.log(this.reader.read(42)); return 0.0; } }"""
        write(main, source)
        if dep == "1":
            run(app, "install", "--registry", registry)
        for call in ("read(42)", 'read("ticket")', 'make()'):
            restricted = source.replace("read(42)", call)
            write(main, restricted)
            run(app, "check", error="unavailable dependency Cli")
            run(app, "run", error="unavailable dependency Cli")
            write(main, "import { ApiApplication } from '@naxus/app';\n" +
                  restricted.replace("class App", "@ApiApplication() class App"))
            for flags in ([], ["--release"]):
                assert run(app, "run", *flags) == ("42" if call == "read(42)" else "99")


def official(app):
    write(app / "naxus.toml", 'name="official"\nversion="1"')
    names = ["HttpCompose", "HttpServer", "ProvideHttp", "HttpOptions", "Controller",
             "Head", "CookieOptions", "Get", "Post", "Put", "Delete", "HttpRequest", "HttpResponse"]
    for spec in [*names, ", ".join(names)]:
        write(app / "src/main.nx", "import { " + spec + " } from '@naxus/http';\n"
              "class App { run() { console.log(42); return 0.0; } }")
        run(app, "check")
    assert run(app, "run") == "42"
    for name in ("Module", "ApiApplication", "WebApplication", "DesktopApplication"):
        write(app / "src/main.nx", "import { " + name + " } from '@naxus/app';\n"
              "class App { run() { return 0.0; } }")
        run(app, "check")
    imports = ("import { ApiApplication, WebApplication, DesktopApplication, Module } from '@naxus/app';\n"
               "import { HttpServer } from '@naxus/http';\n")
    server = "class App { constructor(private server: HttpServer) {} run() { console.log(1); return 0.0; } }"
    write(app / "src/main.nx", imports + server)
    run(app, "check", error="unavailable dependency Cli -> @naxus/http/HttpServer")
    write(app / "src/main.nx", imports + "@ApiApplication() " + server)
    run(app, "check")
    write(app / "src/main.nx", "import { RequestPermit, nx_web_now } from '@naxus/http/request-io';\n"
          "import { PgSync } from '@naxus/orm/pg-sync';\nclass App { run() { console.log(42); return 0.0; } }")
    run(app, "check")


def kinds(lib, app):
    source = lib / "src/other/book-service.nx"
    for kind in ["Api", "Web", "Desktop", "Cli"]:
        write(source, service.replace("Kind.Cli", f"Kind.{kind}"))
        for active in ["Api", "Web", "Desktop", "Cli"]:
            args = "{ root: AppComponent }" if active == "Desktop" else ""
            prefix = ""
            annotation = ""
            if active != "Cli":
                prefix = f"import {{ {active}Application as Entry }} from '@naxus/app';\n"
                annotation = f"@Entry({args})\n"
            if active == "Desktop":
                write(app / "src/app-component.nx", "class AppComponent {}")
                prefix += "import { AppComponent } from './app-component.nx';\n"
            write(app / "src/main.nx", prefix + use.replace("class App", annotation + "class App"))
            run(app, "check", error=None if active == kind else f"unavailable dependency {active}")
    for tags in ["@ApiApplication() @ApiApplication()", "@ApiApplication() @WebApplication()"]:
        write(app / "src/main.nx", "import { ApiApplication, WebApplication } from '@naxus/app';\n"
              + use.replace("class App", tags + " class App"))
        run(app, "check", error="multiple application decorators")
    write(app / "src/main.nx", use.replace("class App", "@ApiApplication() class App"))
    run(app, "check", error="missing application import")
    write(app / "src/api-application.nx", "@decorator() class ApiApplication {}")
    write(source, service.replace("Kind.Cli", "Kind.Api"))
    write(app / "src/main.nx", "import { ApiApplication } from './api-application.nx';\n"
          + use.replace("class App", "@ApiApplication() class App"))
    run(app, "check", error="unavailable dependency Cli")
    write(app / "src/main.nx", use)
    write(source, service)


def calls(app):
    write(app / "naxus.toml", 'name="calls"\nversion="1"')
    platform = "import { Available as Limit, ApplicationKind as Kind } from '@naxus/platform';\n"
    write(app / "src/ticket.nx", platform + "@Limit(Kind.Api) struct Ticket { value: int; }")
    main = app / "src/main.nx"
    imports = "import { Ticket } from './ticket.nx';\n"
    helper = "make(): int { let t = new Ticket { value: 42 }; return t.value; }"
    body = "class App { " + helper + " run() { console.log(this.make()); return 0.0; } }"
    write(main, imports + body)
    run(app, "check", error="unavailable dependency Cli")
    write(main, imports + body.replace("this.make()", "1"))
    run(app, "check")
    write(main, "import { ApiApplication } from '@naxus/app';\n" + imports + "@ApiApplication() " + body)
    assert run(app, "run") == "42"
    write(app / "src/reader.nx", imports + "class Reader { " + helper + " }")
    write(main, "import { Reader } from './reader.nx';\nclass App { constructor(private reader: Reader) {} "
          "run() { console.log(this.reader.make()); return 0.0; } }")
    run(app, "check", error="reader.nx/Reader.make")
    write(app / "src/native-ffi.nx", platform + """
@Limit(Kind.Api) extern "C" function getpid(): CInt;
@Limit(Kind.Cli) extern "C" function getppid(): CInt;""")
    write(main, "import { getpid, getppid } from './native-ffi.nx';\n"
          "class App { run() { let value = getpid(); return 0.0; } }")
    run(app, "check", error="unavailable dependency Cli")
    write(main, main.read_text().replace("= getpid()", "= getppid()"))
    run(app, "check")


def reexports(ws):
    write(ws / "naxus.workspace.toml", '[packages]\nbooks="books"\npublic="public"\nshop="shop"')
    lib = ws / "books"
    library(lib, "1.0.0", "internal")
    path = lib / "src/internal/book-service.nx"
    write(path, service.replace("@Available(ApplicationKind.Cli)", ""))
    gateway = ws / "public"
    write(gateway / "naxus.toml", 'name="public"\nversion="1"\n[dependencies]\nbooks="workspace:books"')
    write(gateway / "src/main.nx", """import { Module } from '@naxus/app';
import { BookService as Catalogue } from 'books/catalog';
@Module({ exports: [Catalogue] })
class PublicModule {}""")
    app = ws / "shop"
    write(app / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\npublic="workspace:public"')
    write(app / "src/main.nx", "import { WebApplication } from '@naxus/app';\n"
          + use.replace("books/catalog", "public").replace("class App", "@WebApplication() class App"))
    output = ws / ".naxus/out/public/debug/public.nxi"
    for modes in ["ApplicationKind.Web, ApplicationKind.Cli", "ApplicationKind.Cli"]:
        write(lib / "src/internal/helper.nx", "import { Available, ApplicationKind } from '@naxus/platform';\n"
              + f"@Available({modes}) class Helper {{ value(): int {{ return 42; }} }}")
        if "Web" in modes:
            run(gateway, "check", error="missing @Available for public type /catalog/BookService")
        else:
            run(gateway, "check", error="contradictory @Available for /catalog/BookService")
            assert output.read_text() == before
        write(path, service.replace("ApplicationKind.Cli", modes))
        run(gateway, "build")
        text = output.read_text()
        assert "/BookService from books/catalog" in text and "Helper" not in text
        if "Web" in modes:
            assert "@Available(Web, Cli)" in text
            before = text
            assert run(app, "run") == "42"
        else:
            assert before.replace("@Available(Web, Cli)", "@Available(Cli)") == text
            run(app, "check", error="unavailable dependency Web")
    write(path, service.replace("Kind.Cli", "Kind.Web"))
    run(gateway, "check", error="dependency excludes a declared application kind")


def development_rejections(base):
    for local in (True, False):
        root = base / ("workspace" if local else "registry")
        app = root / "demo"
        if local:
            write(root / "naxus.workspace.toml",
                  '[packages]\ndemo="demo"\nleft="left"\nright="right"\n')
        paths = {name: (root / name if local else root / "mirror" / name / "1.0.0")
                 for name in ("left", "right")}
        def rule(dep):
            return "workspace:" + dep if local else "1"
        write(app / "naxus.toml", f'name="demo"\nversion="1"\n[dev-dependencies]\nleft="{rule("left")}"')
        write(app / "src/main.nx", "class App { run() { return 0.0; } }")
        write(app / "src/consumer.test.nx", """import { Test, Expect } from '@naxus/test';
import { App as Other } from 'left';
class ConsumerTest {
  @Test("private app") reads() { Expect.equal(1, 1); }
}""")
        for name in paths:
            write(paths[name] / "naxus.toml", f'name="{name}"\nversion="1.0.0"')
            write(paths[name] / "src/main.nx", "class App { run() { return 0.0; } }")
        if not local:
            run(app, "install", "--from", str(root / "mirror"))
        run(app, "check")
        run(app, "test", error="cannot import application")
        for name, dep in [("left", "right"), ("right", "left")]:
            write(paths[name] / "naxus.toml", f'name="{name}"\nversion="1.0.0"\n[dependencies]\n{dep}="{rule(dep)}"')
        if local:
            run(app, "test", error="cycle")
        else:
            fresh = root / "fresh"
            write(fresh / "naxus.toml", (app / "naxus.toml").read_text())
            run(fresh, "install", "--from", str(root / "mirror"), error="package cycle")
            assert not (fresh / "naxus.lock").exists()


def exercise():
    optional_fields(root / "optional")
    object_parameter(root / "coordinates")
    development_rejections(root / "development")
    reexports(root / "reexports")
    calls(root / "calls")
    official(root / "official")
    official_changes(root / "official-changes")
    author_checks(root / "author")
    ws = root / "workspace"
    lib = ws / "books"
    write(ws / "naxus.workspace.toml", '[packages]\nshop="shop"\nbooks="books"')
    registry = root / "registry"
    write(registry / ".naxus-registry", "public-test")
    (registry / "books").mkdir()
    build_inputs(registry)
    method_limits(registry)
    definition = ws / ".naxus/out/books/debug/books.nxi"
    for version, folder in [("1.0.0", "internal"), ("1.0.1", "other")]:
        library(lib, version, folder)
        consumer(ws / "shop", "workspace:books")
        run(lib, "check")
        run(lib, "build")
        text = definition.read_text()
        assert "/catalog/BookService" in text and "value(): int;" in text
        assert "Helper" not in text and "return" not in text and "Available(Cli)" in text
        if version == "1.0.0":
            run(lib, *approve(lib, str(registry)))
            consumer(root / "before-move", version, registry)
            original = text
            (lib / "src/internal/book-service.nx").unlink()
        else:
            assert original == text
        library(root / "mirror/books" / version, version, folder)
        consumer(root / ("client-" + version), version)
    write(lib / "src/main.nx", entry.replace("{ Module }", "{ Module as Library }").replace("@Module(", "@Library("))
    run(lib, "check")
    run(ws / "shop", "check")
    write(lib / "src/main.nx", entry)
    moved = lib / "src/other/book-service.nx"
    write(moved, service.replace("this.helper.value()", '"invalid"'))
    run(lib, *approve(lib, str(registry)), error="expected int result")
    assert not (registry / "books/1.0.1").exists()
    write(moved, service)
    run(lib, *approve(lib, str(registry)))
    released = registry / "books/1.0.1"
    assert (released / "books.nxi").read_bytes() == definition.read_bytes()
    assert {f.name for f in released.iterdir()} == {
        "books.nxi", "books.nxi.inputs", "books.nxi.o", "naxus.toml"}
    client = root / "installed"
    consumer(client, "1", registry)
    installed = client / ".naxus/packages/books/1.0.1"
    assert not (installed / "src").exists()
    assert not (installed / "books.nxi.o").stat().st_mode & 0o222
    write(client / "src/main.nx", "import { ApiApplication } from '@naxus/app';\n"
          + use.replace("class App", "@ApiApplication() class App"))
    run(client, "check", error="unavailable dependency")
    # Re-export from a workspace through an alias without installing a
    # direct dependency in the app or exposing the implementation files.
    bridge = root / "bridge"
    write(bridge / "naxus.workspace.toml", '[packages]\nshop="shop"\npublic="public"')
    write(bridge / "public/naxus.toml", 'name="public"\nversion="1"\n[dependencies]\nbooks="1"')
    write(bridge / "public/src/main.nx", """import { Module } from '@naxus/app';
import { BookService as Catalogue } from 'books/catalog';
@Module({ exports: [Catalogue] }) class PublicModule {}""")
    shop = bridge / "shop"
    write(shop / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\npublic="workspace:public"')
    write(shop / "src/main.nx", use.replace("books/catalog", "public"))
    run(shop, "install", "--registry", str(registry))
    assert run(shop, "run") == "42"
    write(shop / "src/main.nx", use)
    run(shop, "check", error="undeclared dependency")
    public = root / "standalone"
    write(public / "naxus.toml", 'name="public"\nversion="1.0.0"\n[dependencies]\nbooks="1"')
    write(public / "src/main.nx", (bridge / "public/src/main.nx").read_text())
    (registry / "public").mkdir()
    run(public, "install", "--registry", str(registry))
    run(public, "build")
    run(public, *approve(public, str(registry)))
    facade = registry / "public/1.0.0"
    assert not (facade / "src").exists()
    assert "/BookService from books/catalog" in (facade / "public.nxi").read_text()
    indirect = root / "indirect"
    write(indirect / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\npublic="1"')
    entrypoint = indirect / "src/main.nx"
    forwarded = use.replace("books/catalog", "public")
    write(entrypoint, forwarded)
    run(indirect, "install", "--registry", str(registry))
    assert run(indirect, "run") == "42"
    write(entrypoint, "import { ApiApplication } from '@naxus/app';\n" +
          forwarded.replace("class App", "@ApiApplication() class App"))
    run(indirect, "check", error="unavailable dependency")
    write(entrypoint, use)
    run(indirect, "check", error="undeclared dependency")
    obj = released / "books.nxi.o"
    original = obj.read_bytes()
    obj.write_bytes(original + b"changed")
    bad = root / "bad-object"
    write(bad / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\nbooks="1.0.1"')
    run(bad, "install", "--registry", str(registry), error="public definition mismatch")
    assert not (bad / "naxus.lock").exists()
    obj.write_bytes(original)
    receipt = released / "books.nxi.inputs"
    saved = receipt.read_text()
    assert "arm64-apple-macos" in saved
    receipt.write_text(saved.replace("arm64-apple-macos", "other-abi"))
    wrong = root / "bad-abi"
    write(wrong / "naxus.toml", (bad / "naxus.toml").read_text())
    run(wrong, "install", "--registry", str(registry), error="public definition mismatch")
    assert not (wrong / "naxus.lock").exists()
    receipt.write_text(saved)
    scalar_methods(registry)
    kinds(lib, ws / "shop")
    impl = lib / "src/other/book-service.nx"
    write(impl, service.replace("Kind.Cli", "Kind.Api"))
    run(ws / "shop", "check", error="unavailable dependency")
    write(impl, service.replace("value(): int", "value(): List<Helper>"))
    for action in ["check", "build"]:
        run(lib, action, error="private type in public API")
    write(impl, service)
    for path in ["", ".", "../x", "x//y", "/x"]:
        write(lib / "src/catalog-module.nx", catalog.replace("./internal/", "./other/").replace('"catalog"', f'"{path}"'))
        run(lib, "check", error="invalid public path")
    write(lib / "src/main.nx", "class App { run() { return 0.0; } }")
    run(ws / "shop", "check", error="cannot import application")
    mirror = root / "mirror/books/2.0.0"
    write(mirror / "naxus.toml", 'name="books"\nversion="2.0.0"')
    write(mirror / "src/main.nx", "class App { run() { return 0.0; } }")
    client = root / "app-import"
    write(client / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\nbooks="2"')
    write(client / "src/main.nx", use)
    run(client, "install", "--from", str(root / "mirror"))
    run(client, "check", error="cannot import application")
    for package, dependency in [("left", "right"), ("right", "left")]:
        folder = root / "mirror" / package / "1.0.0"
        write(folder / "naxus.toml", f'name="{package}"\nversion="1.0.0"\n[dependencies]\n{dependency}="1"')
        write(folder / "src/main.nx", "import { Module } from '@naxus/app'; @Module({ exports: [] }) class Library {}")
    client = root / "cycle"
    write(client / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\nleft="1"')
    write(client / "src/main.nx", "class App { run() { return 0.0; } }")
    run(client, "install", "--from", str(root / "mirror"), error="package cycle")
    assert not (client / "naxus.lock").exists()
    # Both branches can depend on the same leaf. A second visit alone is not a cycle.
    for package in ["left", "right", "leaf"]:
        folder = root / "mirror" / package / "1.0.0"
        dependencies = "" if package == "leaf" else '\n[dependencies]\nleaf="1"'
        write(folder / "naxus.toml", f'name="{package}"\nversion="1.0.0"' + dependencies)
        write(folder / "src/main.nx", "import { Module } from '@naxus/app'; @Module({ exports: [] }) class Library {}")
    write(client / "naxus.toml", 'name="shop"\nversion="1"\n[dependencies]\nleft="1"\nright="1"')
    run(client, "install", "--from", str(root / "mirror"))
    run(client, "check")
    assert (client / "naxus.lock").read_text().count("leaf 1.0.0 ") == 1


if __name__ == "__main__":
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        exercise()
    print("Workspace, native packages and source mirror public imports, relocation and rejection cases passed")
