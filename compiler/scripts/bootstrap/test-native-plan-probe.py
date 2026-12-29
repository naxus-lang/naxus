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
    subprocess.run([SDK / "bin/naxus-compiler", "build", source / "main.nx", SDK,
                    root / "probe", "--release"], cwd=root, check=True, timeout=240)
    return root / "probe/naxus"


def exercise(root, probe):
    def observe(folder, *args, count=1, error=None):
        p = subprocess.run([probe, *args], cwd=folder, text=True, capture_output=True, timeout=60,
                           env=dict(os.environ, NAXUS_SDK=str(SDK), NAXUS_BOOTSTRAP_TRACE="1"))
        assert p.returncode == int(bool(error)), p
        if error:
            assert error in p.stdout and "link\t" not in p.stderr, p
        assert p.stdout.splitlines().count("extract usage") == count, p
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


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        exercise(root / "cases", compiler(root / "tool"))
