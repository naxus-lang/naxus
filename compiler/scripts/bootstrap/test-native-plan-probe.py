"""Observe checked calls and extraction count in an isolated compiler."""
from pathlib import Path
from publication_fixture import approve
import os
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
fixtures = runpy.run_path(str(HERE / "test-native-plan.py"))
SDK, run, project, library, inputs = (fixtures[k] for k in ("SDK", "run", "project", "library", "inputs"))


def compiler(root):
    for name in ("compiler", "tooling"):
        shutil.copytree(ROOT / name / "src", root / name / "src")
        shutil.copy(ROOT / name / "naxus.toml", root / name)
    (root / "naxus.workspace.toml").write_text('[packages]\ncompiler="compiler"\ntooling="tooling"\n')
    # The JS-only extraction test deliberately exercises the private driver.
    shutil.copyfile(HERE / "fixtures/comparison/application-target.nx",
                    root / "tooling/src/project/application-target.nx")
    source = root / "compiler/src"

    def inject(path, token, replacement):
        path = source / path
        text = path.read_text()
        assert text.count(token) == 1, path
        path.write_text(text.replace(token, replacement))

    # Same width, different instruction. Neither SDK selection nor the
    # physical linker, cache, project driver, tooling or PM need to know.
    for path in ("semantic/body/object-methods.nx", "codegen/llvm/body-emitter.nx",
                 "native/linker/native-reachability.nx", "native/linker/native-selection.nx"):
        inject(path, '"library:"', '"foreign:"')
    inject("semantic/body/module-methods.nx", "    return true;\n  }\n\n  receiver(", """
    for (let probe = 0; probe < scratch.length(); probe = probe + 1) {
      if (scratch[probe].op.startsWith("invoke:nxunit_")) { console.log("verification call"); }
    }
    return true;
  }

  receiver(""")
    inject("native/linker/native-selection.nx", "    // The standalone", """
    console.log("extract usage");
    // The standalone""")
    inject("native/linker/native-selection.nx", "    let names = usage.links();", """
    let names = usage.links();
    if (names.length() > 0) {
      if (names[0] == "broken") { names.add("absent"); }
    }""")
    inject("native/sdk/sdk-provider.nx", '    let path = dir + "naxus_"',
           '    console.log("provider " + contract);\n    let path = dir + "naxus_"')
    inject("native/sdk/sdk-libraries.nx", 'let path = sdk + "/runtime/naxus_libraries.txt";',
           'console.log("library table"); let path = sdk + "/runtime/naxus_libraries.txt";')
    inject("codegen/js/js-inputs.nx", "  load(links: JsPlan, options: List<string>): int {",
           '  load(links: JsPlan, options: List<string>): int { console.log("JS plan");')
    inject("codegen/js/js-selection.nx", "    if (kind == JsKind.Runtime)",
           '    console.log("JS instruction", i);\n    if (kind == JsKind.Runtime)')
    subprocess.run([SDK / "bin/naxus-compiler", "build", source / "main.nx", SDK,
                    root / "probe", "--release"], cwd=root, check=True, timeout=240)
    return root / "probe/naxus"


def server(root, streams):
    # Keep the handle inside the ordinary method. Only a string crosses
    # the request boundary. The same application exposes SSE and WebSocket.
    app = project(root / "server", "server")
    src = app / "src"
    shutil.copytree(streams["EXAMPLE"], src, dirs_exist_ok=True)
    controller = src / "api-controller.nx"
    edit = streams["PROTOCOL"]["change"]
    edit(controller, "class ApiController {", "class ApiController {\n  constructor(private codec: Codec) {}")
    edit(controller, 'health() {\n    return Http.ok("ok");',
         'health() {\n    return Http.ok(this.codec.read());')
    controller.write_text("import { Codec } from './codec.nx';\n" + controller.read_text())
    (src / "codec.nx").write_text("""import { IoFile, nx_io_open_text } from '@naxus/io/io-ffi';
import { TextReader } from '@naxus/io/text-reader';
class Codec {
  read(): string {
    let reader = new TextReader { handle: nx_io_open_text("input", 3) };
    reader.check("openText");
    let value = reader.readAll();
    reader.close();
    return value;
  }
}
""")
    return app


def providers(root, observe):
    streams = runpy.run_path(str(HERE / "http-stream-links.py"))
    app = server(root, streams)
    sdk = shutil.copytree(SDK, root / "private")
    runtime = sdk / "runtime"
    edit = streams["PROTOCOL"]["change"]
    # Converge on digest from both the stream and the codec. Give two
    # different libraries the same search directory in this private SDK.
    table = runtime / "naxus_libraries.txt"
    edit(table, "iconv\n", "iconv openssl@3 openssl/ssl.h\n")
    allowed = table.read_bytes()
    codec = runtime / "naxus_cp932.txt"
    shared = codec.read_bytes() + b"depend digest\n"
    digest = runtime / "naxus_digest.txt"
    original = digest.read_bytes()
    subprocess.run(["/usr/bin/clang", "-fmodules", "-fobjc-arc", f"-fmodules-cache-path={root / 'modules'}",
                    "-I", runtime, "-c", HERE / "fixtures/http-response/digest-macos.m",
                    "-o", runtime / "platform.o"], check=True)
    for profile, flags in (("debug", ()), ("release", ("--release",))):
        binary = app / "out" / profile / "server"
        for platform, retained in ((False, False), (True, False), (True, True), (False, True)):
            digest.write_bytes(b"object platform\n" if platform else original)
            codec.write_bytes(shared + (b"library crypto\n" if retained else b""))
            result = observe(app, "build", *flags, "--explain-cache", sdk=sdk)
            observed = result.stdout.splitlines()
            for name in ("sse", "ws", "cp932", "digest"):
                assert observed.count("provider " + name) == 1, result
            assert observed.count("library table") == 1, result
            args = inputs(result)
            assert sum(a.startswith("-I") for a in args) == sum(a.startswith("-L") for a in args) == 1, args
            assert args.count("-liconv") == 1, args
            assert [Path(a).name for a in args].count("platform.o") == int(platform)
            crypto = int(not platform or retained)
            assert args.count("-lcrypto") == crypto, args
            deps = subprocess.check_output(["otool", "-L", binary], text=True)
            assert deps.count("libcrypto.") == crypto and deps.count("libiconv.") == 1, deps
        saved = binary.read_bytes()
        table.write_text("crypto\n")
        failed = observe(app, "build", *flags, "--explain-cache", sdk=sdk, error="requested library\niconv\n")
        assert "IR cache hit" in failed.stdout and "llvm\t" not in failed.stderr, failed
        assert binary.read_bytes() == saved
        table.write_bytes(allowed)
        assert inputs(observe(app, "build", *flags, sdk=sdk)) == args
        assert binary.read_bytes() == saved
        print(profile, "one provider closure, one library table, shared search path, rejection and recovery")


def exercise(root, probe):
    def observe(folder, *args, count=1, error=None, sdk=SDK):
        p = subprocess.run([probe, *args], cwd=folder, text=True, capture_output=True, timeout=60,
                           env=dict(os.environ, NAXUS_SDK=str(sdk), NAXUS_BOOTSTRAP_TRACE="1"))
        assert p.returncode == int(bool(error)), p
        if error:
            assert error in p.stdout and "link\t" not in p.stderr, p
        assert p.stdout.splitlines().count("extract usage") == count, p
        if count:
            assert "JS plan" not in p.stdout and "JS instruction" not in p.stdout, p
        return p

    registry = root / "mirror"
    registry.mkdir(parents=True)
    (registry / ".naxus-registry").write_text("example\n")
    library(root, registry, "leaf", "return 42;", ())
    library(root, registry, "broken", "return 42;", ())
    author = project(root / "author", "reader", '[dependencies]\nleaf="1"\n')
    run(author, "install", "--registry", registry)
    (author / "src/main.nx").write_text(
        "import { Module } from '@naxus/app'; import { Reader } from './reader.nx'; "
        "@Module({ exports: [Reader] }) class Lib {}")
    (author / "src/reader.nx").write_text(
        "import { Leaf } from 'leaf'; class Reader { constructor(private n: Leaf) {} "
        "value(): int { return this.n.value(); } }")
    app = project(root / "app", "demo", '[dependencies]\nreader="1"\n')
    main = app / "src/main.nx"
    main.write_text("import { Reader } from 'reader'; class App { constructor(private r: Reader) {} "
                    "run() { console.log(this.r.value()); return 0.0; } }")
    for profile, flags in (("debug", ()), ("release", ("--release",))):
        run(author, "build", *flags)
        record = author / "out" / profile / "reader.nxi.inputs"
        original = record.read_bytes()
        observe(author, "build", *flags)
        assert record.read_bytes() == original and b"dependency link leaf " in original
    (registry / "reader").mkdir()
    run(author, *approve(author, registry))
    run(app, "install", "--registry", registry)
    for flags in ((), ("--release",)):
        expected = inputs(run(app, "build", *flags))
        assert len([arg for arg in expected if arg.endswith(".nxi.o")]) == 2
        assert inputs(observe(app, "build", *flags)) == expected
        direct = app / ("release" if flags else "debug")
        assert inputs(observe(app, "build", main, SDK, direct, *flags)) == expected
        assert subprocess.check_output([direct / "naxus"]) == b"42\n"

    # Force a source distribution. The unused second receiver must be
    # checked for interface agreement even when no application body calls it.
    lib = project(root / "source", "source", '[dependencies]\nleaf="1"\n')
    run(lib, "install", "--registry", registry)
    (lib / "src/main.nx").write_text(
        "import { Module } from '@naxus/app'; import { Public } from './public.nx'; "
        "import { Hidden } from './hidden.nx'; @Module({ exports: [Public, Hidden] }) class Lib {}")
    (lib / "src/public.nx").write_text(
        "import { Get } from '@naxus/http'; class Public { value(): int { return 42; } }")
    (lib / "src/hidden.nx").write_text(
        "import { Leaf } from 'leaf'; class Hidden { constructor(private n: Leaf) {} "
        "value(): int { return this.n.value(); } }")
    run(lib, "build")
    (registry / "source").mkdir()
    run(lib, *approve(lib, registry))
    assert (registry / "source/1.0.0/src/hidden.nx").exists()
    consumer = project(root / "consumer", "demo", '[dependencies]\nsource="1"\n')
    run(consumer, "install", "--registry", registry)
    entry = consumer / "src/main.nx"
    entry.write_text(main.read_text().replace("Reader", "Public").replace("'reader'", "'source'"))
    for command in (("check",), ("build",), ("build", entry, SDK, root / "direct")):
        result = observe(consumer, *command, count=int(command[0] == "build"))
        assert "verification call" in result.stdout, result
        assert ".nxi.o" not in result.stderr, result
    assert subprocess.check_output([root / "direct/naxus"]) == b"42\n"
    entry.write_text(entry.read_text().replace("Public", "Hidden"))
    assert any(s.endswith("/leaf.nxi.o") for s in inputs(observe(consumer, "build")))
    broken = project(root / "broken-app", "demo", '[dependencies]\nbroken="1"\n')
    run(broken, "install", "--registry", registry)
    (broken / "src/main.nx").write_text(main.read_text().replace("Reader", "Broken").replace("reader", "broken"))
    observe(broken, "build", error="missing native dependency")
    assert not (broken / "out/debug/demo").exists()
    print("renamed declaration, once per unit, verification-only calls, missing target OK")
    providers(root, observe)
    js = runpy.run_path(str(HERE / "test-js-plan.py"))
    client = project(root / "client", "client")
    js["target"](client, "js")
    (client / "src/main.nx").write_text(
        'class App { run() { let s = "𠮷a"; console.log(s.length()); return 0.0; } }')
    for profile, flags in js["PROFILES"]:
        result = observe(client, "build", *flags, count=0)
        rows = result.stdout.splitlines()
        sites = [rows[i + 1] for i, row in enumerate(rows) if row == "JS instruction"]
        assert all(site.isdecimal() for site in sites), result
        assert sites and len(sites) == len(set(sites)) and rows.count("JS plan") == 1, result
        assert "link\t" not in result.stderr and "library table" not in rows, result
        js["execute"](client / "out" / profile / "main.mjs", "2\n")
        print(profile, "JS instructions visited once without Native selection")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        exercise(root / "cases", compiler(root / "tool"))
