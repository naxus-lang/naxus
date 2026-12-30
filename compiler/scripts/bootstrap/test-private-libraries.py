"""Private native publication, installation and relocation through the real CLI."""
from hashlib import sha256
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from publication_fixture import approve
from publication_cases import invoke

WEB = runpy.run_path(str(Path(__file__).with_name("test-static-web.py")))
PLATFORM = "arm64-apple-macos"


def dylib(output, source, *links):
    subprocess.run(["/usr/bin/clang", "-dynamiclib", "-Wl,-headerpad_max_install_names",
                    "-x", "c", "-", *(["-x", "none", *links] if links else []), "-install_name", output,
                    "-o", output], input=source, text=True, check=True)


def imports(path):
    return subprocess.check_output(["/usr/bin/otool", "-L", path], text=True).splitlines()[1:]


def author(lib):
    src = lib / "src"
    src.mkdir(parents=True)
    vendor = lib / "vendor"
    vendor.mkdir()
    (lib / "naxus.toml").write_text('name="tools"\nversion="1.0.0"\n[libraries]\n'
                                    'default=["absent.a"]\nmacos=["vendor/libouter.dylib"]\n')
    (src / "main.nx").write_text("""import { Module } from '@naxus/app';
import { Reader } from './reader.nx';
@Module({ exports: [Reader] })
class Tools {}
""")
    (src / "reader.nx").write_text("""import { answer } from './answer-ffi.nx';
class Reader {
  value(): int { return int(answer()); }
}
""")
    (src / "answer-ffi.nx").write_text('extern "C" function answer(): CInt;\n')
    base = vendor / "libbase.dylib"
    dylib(base, "int inner(void) { return 31; }")
    dylib(vendor / "libouter.dylib", "extern int inner(void); int answer(void) { return inner()+11; }", base)
    return base


def alternatives(lib):
    base = author(lib)
    manifest = lib / "naxus.toml"
    manifest.write_text(manifest.read_text().replace('"vendor/libouter.dylib"]',
                                                    '"vendor/libouter.dylib", "vendor/libreport.dylib"]'))
    src = lib / "src"
    (src / "report-ffi.nx").write_text('extern "C" function report(): CInt;\n')
    file = src / "reader.nx"
    file.write_text("import { report } from './report-ffi.nx';\n" +
                    file.read_text().replace("  value()", "  print(): int { return int(report()); }\n  value()"))
    dylib(lib / "vendor/libreport.dylib", "int report(void) { return 7; }")
    return base


def workspace(sdk, work):
    lib, app = work / "tools", work / "app"
    alternatives(lib)
    project(app)
    (work / "naxus.workspace.toml").write_text('[packages]\napp="app"\ntools="tools"\n')
    (app / "naxus.toml").write_text('name="app"\nversion="1"\n[dependencies]\ntools="workspace:tools"\n')
    report = lib / "vendor/libreport.dylib"
    outer = lib / "vendor/libouter.dylib"
    held = work / "held"
    program = app / "main.nx"
    original = program.read_text()
    for flags in [(), ("--release",)]:
        def build(expr, result, expected):
            program.write_text(original.replace("this.tools.value()", expr))
            args = ("--package", "app")
            output = invoke(sdk, work, *args, "build", *flags, env=dict(os.environ, NAXUS_BOOTSTRAP_TRACE="1"))
            row, = (line.split("\t") for line in output.splitlines() if line.startswith("link\t"))
            assert {p for p in (report, outer) if str(p) in row} == expected, row
            assert invoke(sdk, work, *args, "run", *flags).strip() == result

        build("this.tools.value()", "42", {outer})
        report.rename(held)
        build("this.tools.value()", "42", {outer})
        program.write_text(original.replace("this.tools.value()", "this.tools.print()"))
        error = invoke(sdk, work, "--package", "app", "build", *flags, code=1)
        assert "missing or invalid library" in error and str(report) in error and "report" in error, error
        shutil.copy2(outer, report)
        program.write_text(original)
        error = invoke(sdk, work, "--package", "app", "build", *flags, code=1)
        assert "ambiguous library symbol" in error and "answer" in error and str(outer) in error and str(report) in error
        held.replace(report)
        build("this.tools.print()", "7", {report})
        build("this.tools.value() + this.tools.print()", "49", {outer, report})
        print(flags, "workspace selected direct calls, missing unused accepted, missing used and ambiguous rejected", flush=True)


def project(app):
    app.mkdir()
    (app / "naxus.toml").write_text('name="demo"\nversion="1"\n[dependencies]\ntools="1"\n')
    (app / "main.nx").write_text("""import { Reader } from 'tools';
class App {
  constructor(private tools: Reader) {}
  run() { console.log(this.tools.value()); return 0.0; }
}
""")


def reject_mutations(sdk, work, registry):
    dist = registry / "tools/1.0.0"
    extra = dist / "naxus-native"
    receipt = extra / "receipt"
    lib = extra / PLATFORM / "libbase.dylib"
    for case in ("platform", "origin", "source", "missing", "extra", "renamed", "changed", "detached"):
        app = work / case
        project(app)
        copy = work / "copy"
        shutil.copytree(dist, copy)
        if case == "platform":
            receipt.write_bytes(receipt.read_bytes().replace(b"arm64-apple-macos", b"linux-x86_64"))
        elif case == "origin":
            receipt.write_bytes(b"0" * 40 + receipt.read_bytes()[40:])
        elif case == "source":
            receipt.write_bytes(receipt.read_bytes().replace(b"core ", b"core 0", 1))
        elif case == "missing":
            lib.unlink()
        elif case == "extra":
            shutil.copy2(lib, lib.with_name("libextra.dylib"))
        elif case == "renamed":
            lib.rename(lib.with_name("libother.dylib"))
        elif case == "changed":
            lib.write_bytes(lib.read_bytes() + b"changed")
        else:
            extra.rename(work / "detached-extra")
        report = invoke(sdk, app, "install", "--registry", registry, code=1)
        assert "NX2613" in report and "native attachment" in report, (case, report)
        assert not (app / "naxus.lock").exists()
        assert not (app / ".naxus/packages/tools/1.0.0").exists()
        dist.rename(app / "rejected")
        copy.rename(dist)
    print("Wrong platform, origin, core, missing, extra, renamed, changed and detached inputs rejected", flush=True)


def serve(sdk, work, app, flags, output):
    (app / "main.nx").write_text("""import { Reader } from 'tools';
import { WebApplication } from '@naxus/app';
import { WebServer } from '@naxus/web';
import { Shell } from './shell.nx';
@WebApplication({ root: Shell })
class App {
  constructor(private web: WebServer, private tools: Reader) {}
  run() {
    if (this.tools.value() != 42) { return 1.0; }
    return this.web.listen(8080);
  }
}
""")
    (app / "index.html").write_text("<!doctype html><body><app-root></app-root></body>")
    (app / "shell.html").write_text('<button (click)="increment()">{{ count }}</button>')
    (app / "shell.nx").write_text("""@Component({ selector: "app-root", templateUrl: "./shell.html" })
class Shell {
  count: int = 0;
  increment(): void { this.count = this.count + 1; }
}
""")
    main = app / "main.nx"
    ready = main.read_text()
    main.write_text(ready.replace("!= 42", "!= 43").replace("return 1.0;", "return 17.0;"))
    invoke(sdk, app, "build", *flags)
    stopped = subprocess.run([output / ".naxus-web/native", "--port", str(WEB["free_port"]())],
                             cwd=work, env={"PATH": ""}, timeout=5)
    assert stopped.returncode == 17, stopped
    main.write_text(ready)
    invoke(sdk, app, "build", *flags)
    target = work / ("web-" + output.name) / ".naxus-web"
    shutil.copytree(output / ".naxus-web", target)
    assert {p.name for p in (target / "naxus-libs").iterdir()} == {"libouter.dylib", "libbase.dylib"}
    assert not list((target / "public").rglob("*.dylib"))
    script = (target / "public/main.mjs").read_bytes()
    assert b"libouter" not in script and b"libbase" not in script
    with WEB["listening"](target / "native", work) as port:
        assert WEB["response"](port, "/", "GET")[0] == 200
        assert WEB["response"](port, "/main.mjs", "GET")[3] == script
        WEB["pair"](port, "/naxus-libs/libbase.dylib")
    print(output.name, "relocated Web listener served HTML, private libraries stayed outside public/", flush=True)


def exercise(sdk, work):
    registry, source = work / "registry", work / "author"
    (registry / "tools").mkdir(parents=True)
    (registry / ".naxus-registry").write_text("native-fixture\n")
    base = alternatives(source)
    base.rename(work / "held")
    broken = approve(source, registry, "incomplete")
    report = invoke(sdk, source, *broken, code=1)
    assert "missing shared library" in report and "libbase" in report, report
    assert not list((registry / "tools").iterdir())
    (work / "held").rename(base)
    args = approve(source, registry, "approved")
    # Changes outside the approved commit must never enter the attachment.
    base.write_bytes(b"not part of this release")
    invoke(sdk, source, *args)
    source.rename(work / "author-offline")
    package = registry / "tools/1.0.0"
    core = {"naxus.toml", "tools.nxi", "tools.nxi.inputs", "tools.nxi.o"}
    assert {p.name for p in package.iterdir()} == core | {"naxus-native"}
    extra = package / "naxus-native"
    assert {p.name for p in extra.iterdir()} == {"receipt", PLATFORM}
    receipt = (extra / "receipt").read_text()
    assert receipt.startswith(args[4] + " approved\n") and PLATFORM in receipt, receipt
    assert str(source) not in receipt and "link shared libouter.dylib" in receipt
    libs = extra / PLATFORM
    assert "link shared libreport.dylib" in receipt
    assert {p.name for p in libs.iterdir()} == {"libouter.dylib", "libbase.dylib", "libreport.dylib"}
    for path in [*(package / name for name in core), *libs.iterdir()]:
        assert sha256(path.read_bytes()).hexdigest() in receipt, path
    assert all(str(work) not in line for lib in libs.iterdir() for line in imports(lib))
    print("Approved four-file core plus independent and indirect libraries, original checkout offline", flush=True)
    reject_mutations(sdk, work, registry)
    app = work / "app"
    project(app)
    invoke(sdk, app, "install", "--registry", registry)
    installed = app / ".naxus/packages/tools/1.0.0/naxus-native"
    assert (installed / "receipt").read_text() == receipt
    for item in [installed / "receipt", *(installed / PLATFORM).iterdir()]:
        assert item.stat().st_mode & 0o222 == 0, item
    registry.rename(work / "registry-offline")
    main = app / "main.nx"
    original = main.read_text()
    for mode, flags in [("debug", ()), ("release", ("--release",))]:
        main.write_text(original)
        invoke(sdk, app, "build", *flags)
        output = app / "out" / mode
        libs = output / "naxus-libs"
        assert {p.name for p in libs.iterdir()} == {"libouter.dylib", "libbase.dylib", ".version"}
        assert invoke(sdk, app, "run", *flags).strip() == "42"
        other = work / ("moved-" + mode)
        other.mkdir()
        shutil.copy2(output / "demo", other / "demo")
        shutil.copytree(libs, other / "naxus-libs")
        assert all(str(work) not in row for row in imports(other / "demo"))
        assert subprocess.check_output([other / "demo"], env={}, cwd=other, text=True).strip() == "42"
        for expr, result, selected in [
            ("this.tools.print()", "7", {"libreport.dylib"}),
            ("this.tools.value() + this.tools.print()", "49", {"libbase.dylib", "libouter.dylib", "libreport.dylib"}),
        ]:
            main.write_text(original.replace("this.tools.value()", expr))
            assert invoke(sdk, app, "run", *flags).strip() == result
            assert {p.name for p in libs.glob("*.dylib")} == selected
        main.write_text("class App { run() { return 0.0; } }\n")
        invoke(sdk, app, "build", *flags)
        assert not libs.exists()
        print(mode, "offline build, run, moved program, unused package retirement passed", flush=True)
        serve(sdk, work, app, flags, output)
    invoke(sdk, app, "clean")
    for mode in ("debug", "release"):
        assert not (app / "out" / mode / "naxus-libs").exists()


def archive(sdk, work):
    registry = work / "registry"
    (registry / "tools").mkdir(parents=True)
    (registry / ".naxus-registry").write_text("static-fixture\n")
    lib = work / "source"
    author(lib)
    (lib / "naxus.toml").write_text('name="tools"\nversion="1.0.0"\n[libraries]\n'
                                    'macos=["vendor/libanswer.a", "-liconv"]\n')
    obj = work / "answer.o"
    source = """#include <iconv.h>
int answer(void) {
  iconv_t cd = iconv_open("UTF-16LE", "UTF-8");
  if (cd == (iconv_t)-1) return -1;
  return iconv_close(cd) == 0 ? 42 : -1;
}
"""
    subprocess.run(["/usr/bin/clang", "-x", "c", "-c", "-", "-o", obj], input=source, text=True, check=True)
    subprocess.run(["/usr/bin/ar", "-rcs", lib / "vendor/libanswer.a", obj], check=True)
    invoke(sdk, lib, *approve(lib, registry, "static"))
    native = registry / "tools/1.0.0/naxus-native"
    receipt = (native / "receipt").read_text()
    assert "link static libanswer.a\n" in receipt and "link system -liconv\n" in receipt, receipt
    assert [p.name for p in (native / PLATFORM).iterdir()] == ["libanswer.a"]
    app = work / "client"
    project(app)
    invoke(sdk, app, "install", "--registry", registry)
    registry.rename(work / "offline")
    lib.rename(work / "unavailable")
    assert invoke(sdk, app, "run", "--release").strip() == "42"
    assert not (app / "out/release/naxus-libs").exists()
    print("Static archive linked and system input selected without bundling either at runtime", flush=True)


def collisions(sdk, work):
    registry = work / "registry"
    registry.mkdir()
    (registry / ".naxus-registry").write_text("collisions\n")
    common = work / "common"
    common.mkdir()
    shared = common / "libbase.dylib"

    def make_base(value):
        subprocess.run(["/usr/bin/clang", "-dynamiclib", "-Wl,-headerpad_max_install_names",
                        "-install_name", "@loader_path/libbase.dylib", "-x", "c", "-", "-o", shared],
                       input=f"int inner(void) {{ return {value}; }}", text=True, check=True)

    make_base(31)
    for name in ("one", "two", "three"):
        suffix = name.title()
        if name == "three":
            make_base(32)
        lib = work / name
        src = lib / "src"
        src.mkdir(parents=True)
        (registry / name).mkdir()
        (lib / "naxus.toml").write_text(f'name="{name}"\nversion="1.0.0"\n'
                                        f'[libraries]\nmacos=["lib{name}.dylib"]\n')
        (src / "main.nx").write_text(f"""import {{ Module }} from '@naxus/app';
import {{ Reader{suffix} }} from './reader-{name}.nx';
@Module({{ exports: [Reader{suffix}] }}) class Package{suffix} {{}}
""")
        (src / f"reader-{name}.nx").write_text(f"""import {{ answer_{name} }} from './answer-ffi.nx';
class Reader{suffix} {{ value(): int {{ return int(answer_{name}()); }} }}
""")
        (src / "answer-ffi.nx").write_text(f'extern "C" function answer_{name}(): CInt;\n')
        shutil.copy2(shared, lib / shared.name)
        dylib(lib / f"lib{name}.dylib", f"extern int inner(void); int answer_{name}(void) {{ return inner()+11; }}", shared)
        invoke(sdk, lib, *approve(lib, registry, name))
    for name in ("two", "three"):
        app = work / ("app-" + name)
        app.mkdir()
        (app / "naxus.toml").write_text(f'name="demo"\nversion="1"\n[dependencies]\none="1"\n{name}="1"\n')
        (app / "main.nx").write_text(f"""import {{ ReaderOne }} from 'one';
import {{ Reader{name.title()} }} from '{name}';
class App {{
  constructor(private a: ReaderOne, private b: Reader{name.title()}) {{}}
  run() {{ console.log(this.a.value() + this.b.value()); return 0.0; }}
}}
""")
        invoke(sdk, app, "install", "--registry", registry)
        if name == "two":
            assert invoke(sdk, app, "run").strip() == "84"
            files = app / "out/debug/naxus-libs"
            assert sorted(p.name for p in files.glob("*.dylib")) == ["libbase.dylib", "libone.dylib", "libtwo.dylib"]
            # Unmanaged additions prevent both replacement and removal.
            (files / "user.txt").write_text("keep")
            assert "unmanaged output" in invoke(sdk, app, "build", code=1)
            assert "unmanaged output" in invoke(sdk, app, "clean", code=1)
            assert (files / "user.txt").read_text() == "keep"
        else:
            report = invoke(sdk, app, "build", code=1)
            assert "conflicting library contents" in report and "libbase.dylib" in report, report
            assert "/one/" in report and "/three/" in report, report
            assert not (app / "out/debug/demo").exists()
    print("Identical indirect libraries coalesced, conflicts named both owners, unmanaged files preserved", flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        workspace(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
    with TemporaryDirectory() as tmp:
        exercise(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
    with TemporaryDirectory() as tmp:
        archive(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
    with TemporaryDirectory() as tmp:
        collisions(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
