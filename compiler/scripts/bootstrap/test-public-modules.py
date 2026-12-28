"""Exercise public import resolution with the built SDK and a local mirror."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys


def run(project, *args, error=None):
    result = subprocess.run([sdk / "bin/naxus", *args], cwd=project, text=True,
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
        run(app, "check", error=expected)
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
    run(lib, "publish", "--to", str(registry))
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


def official(app):
    write(app / "naxus.toml", 'name="official"\nversion="1"')
    names = ["HttpCompose", "HttpServer", "ProvideHttp", "HttpOptions", "Controller",
             "Head", "CookieOptions", "Get", "Post", "Put", "Delete", "HttpRequest", "HttpResponse"]
    for spec in [*names, ", ".join(names)]:
        write(app / "src/main.nx", "import { " + spec + " } from '@naxus/http';\n"
              "class App { run() { console.log(42); return 0.0; } }")
        run(app, "check")
    assert run(app, "run") == "42"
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


def exercise():
    reexports(root / "reexports")
    calls(root / "calls")
    official(root / "official")
    ws = root / "workspace"
    lib = ws / "books"
    write(ws / "naxus.workspace.toml", '[packages]\nshop="shop"\nbooks="books"')
    registry = root / "registry"
    write(registry / ".naxus-registry", "public-test")
    (registry / "books").mkdir()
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
            run(lib, "publish", "--to", str(registry))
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
    write(moved, service.replace("this.helper.value()", "43"))
    run(lib, "publish", "--to", str(registry), error="public definition mismatch")
    assert not (registry / "books/1.0.1").exists()
    write(moved, service)
    run(lib, "publish", "--to", str(registry))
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
