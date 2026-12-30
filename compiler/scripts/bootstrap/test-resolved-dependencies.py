"""Check complete resolution before Native linking or JavaScript publication."""
from pathlib import Path
from publication_fixture import approve
import os
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

SDK = Path(sys.argv[1]).resolve()


def run(folder, *args, error=None, sdk=SDK, compiler=False):
    exe = sdk / "bin" / ("naxus-compiler" if compiler else "naxus")
    result = subprocess.run([exe, *args], cwd=folder, text=True, timeout=60, capture_output=True,
                            env=dict(os.environ, NAXUS_SDK=str(sdk), NAXUS_BOOTSTRAP_TRACE="1"))
    if error:
        assert result.returncode == 1 and error in result.stdout + result.stderr, result
    else:
        assert result.returncode == 0, result
    return result


def objects(result):
    return [Path(arg).name for row in result.stderr.splitlines() if row.startswith("link\t")
            for arg in row.split("\t") if arg.endswith(".nxi.o")]


def project(path, name, extra=""):
    (path / "src").mkdir(parents=True)
    (path / "naxus.toml").write_text(f'name="{name}"\nversion="1.0.0"\n' + extra)
    return path


def library(root, registry, name, value, flags):
    needs = '[dependencies]\nleaf="1"\n' if not value else ""
    author = project(root / name, name, needs)
    service = name.title()
    if needs:
        run(author, "install", "--registry", registry)
        text = ("import { Leaf } from 'leaf';\n"
                f"class {service} {{ constructor(private leaf: Leaf) {{}} "
                "value(): int { return this.leaf.value() + 1; } }")
    else:
        text = f"class {service} {{ value(): int {{ {value} }} }}"
    (author / f"src/{name}.nx").write_text(text + "\n")
    (author / "src/main.nx").write_text("import { Module } from '@naxus/app';\n"
        f"import {{ {service} }} from './{name}.nx';\n"
        f"@Module({{ exports: [{service}] }}) class Library {{}}\n")
    run(author, "build", *flags)
    (registry / name).mkdir(exist_ok=True)
    run(author, *approve(author, registry))
    package = registry / name / "1.0.0"
    assert not (package / "src").exists()
    record = (package / f"{name}.nxi.inputs").read_text()
    profile = "release O2" if flags else "debug O0"
    built = author / "out" / ("release" if flags else "debug") / f"{name}.nxi.inputs"
    assert f"build {profile}\n" in built.read_text()
    assert "build release O2\n" in record, record
    if needs:
        assert record.count("dependency link leaf 1.0.0 ") == 1, record
    return package


def exercise(root, profile, flags):
    registry = root / "mirror"
    registry.mkdir(parents=True)
    (registry / ".naxus-registry").write_text("example\n")
    library(root, registry, "leaf", "return 20;", flags)
    for name in ("left", "right"):
        library(root, registry, name, "", flags)
    other = root / "other"
    other.mkdir()
    (other / ".naxus-registry").write_text("example\n")
    # Only this unused package requires map-1. It shares a short name with
    # the leaf used through two distinct compiled parents.
    unused = library(root / "scoped", other, "leaf",
                     'let m = new Map<string, int> {}; m.set("n", 9); return m["n"];', flags)
    shutil.copytree(unused, registry / "@team/leaf/1.0.0")
    kit = project(registry / "kit/1.0.0", "kit", '[dependencies]\nleaf="1"\n')
    (kit / "src/tool.nx").write_text("class Tool { value(): int { return 8; } }")
    shared = project(registry / "shared/1.0.0", "shared")
    (shared / "src/answer.nx").write_text("class Answer { value(): int { return 42; } }")
    deps = ('[dev-dependencies]\nkit="1"\n[dependencies]\nleft="1"\nright="1"\n'
            '"@team/leaf"="1"\nshared="1"\n')
    app = project(root / "app", "demo", deps)
    main = app / "src/main.nx"
    main.write_text("import { Left } from 'left'; import { Right } from 'right';\n"
                    "class App { constructor(private a: Left, private b: Right) {} "
                    "run() { console.log(this.a.value() + this.b.value()); return 0.0; } }")
    (app / "src/demo.test.nx").write_text(
        "import { Test, Expect } from '@naxus/test'; import { Tool } from 'kit/tool';\n"
        'class DemoTest { constructor(private tool: Tool) {} @Test("kit") '
        'dev() { Expect.equal(this.tool.value(), 8); } }')
    run(app, "install", "--registry", registry)
    lock = app / "naxus.lock"
    pins = lock.read_bytes()
    assert set(row.split()[0] for row in pins.decode().splitlines()[1:]) == {
        "left", "right", "leaf", "@team/leaf", "shared", "kit"}
    cache = app / ".naxus/packages"
    # Install and compile use the same fixed versions without the mirror.
    registry.rename(root / "offline")
    run(app, "install")
    assert lock.read_bytes() == pins
    result = run(app, "run", *flags)
    assert result.stdout.strip().endswith("42"), result
    expected = ["leaf.nxi.o", "left.nxi.o", "right.nxi.o"]
    assert sorted(objects(result)) == expected and "@team/" not in result.stderr, result
    direct = root / "direct"
    built = run(app, "build", main, SDK, direct, *flags, compiler=True)
    assert sorted(objects(built)) == expected, built
    assert subprocess.check_output([direct / "naxus"], text=True).strip() == "42"
    print(profile, "project/direct", objects(result), objects(built), "=> 42")
    assert "1 passed" in run(app, "test", *flags).stdout
    dev = cache / "kit/1.0.0/src/tool.nx"
    original = dev.read_bytes()
    dev.write_bytes(original + b"\n")
    run(app, "check")
    run(app, "build", *flags)
    run(app, "test", *flags, error="package mismatch kit")
    run(app, "install", error="package mismatch kit")
    dev.write_bytes(original)
    assert "1 passed" in run(app, "test", *flags).stdout
    assert lock.read_bytes() == pins
    print(profile, "development mismatch rejected only for install/test, restored")

    source = cache / "shared/1.0.0/src/answer.nx"
    content = source.read_bytes()
    source.write_bytes(content + b"\n")
    run(app, "check", error="package mismatch shared")
    source.write_bytes(content)
    run(app, "check")
    assert lock.read_bytes() == pins
    print(profile, "unused source content mismatch rejected, fixed version reused")

    before = app / "out" / profile / "demo"
    saved = before.read_bytes()
    receipt = cache / "@team/leaf/1.0.0/leaf.nxi.inputs"
    receipt.chmod(0o644)
    valid = receipt.read_text()
    assert "runtime core-1 map-1" in valid
    obj = receipt.with_suffix(".o")
    binary = obj.read_bytes()
    obj.chmod(0o644)
    obj.write_bytes(binary + b"changed")
    run(app, "build", *flags, error="native object or receipt changed")
    assert before.read_bytes() == saved and lock.read_bytes() == pins
    obj.write_bytes(binary)
    run(app, "check")
    isolated = root / "sdk"
    shutil.copytree(SDK, isolated)
    abi = isolated / "runtime/naxus_native_abi.txt"
    supported = abi.read_text()
    abi.write_text(supported.replace("map-1\n", ""))
    error = "unsupported SDK requirement map-1"
    run(app, "check", sdk=isolated, error=error)
    run(app, "install", sdk=isolated, error=error)
    # Explicit SDK differs from the SDK hosting the compiler.
    rejected = run(app, "build", main, isolated, root / "wrong", *flags, compiler=True, error=error)
    assert not objects(rejected) and not (root / "wrong/naxus").exists()
    assert before.read_bytes() == saved and lock.read_bytes() == pins
    print(profile, "unused SDK feature mismatch rejected by install/check/direct")

    # The same source package is usable from both target paths.
    common = ("import { Answer } from 'shared/answer'; "
              "class App { constructor(private ans: Answer) {} "
              "run() { console.log(this.ans.value()); return 0.0; } }")
    main.write_text(common)
    assert run(app, "run", *flags).stdout.strip().endswith("42")
    config = app / "naxus.toml"
    native = config.read_text()
    for target in ("native", "js"):
        config.write_text(native if target == "native" else native.replace("[dev-dependencies]", 'target="js"\n[dev-dependencies]'))
        result = run(app, "build", *flags)
        assert not objects(result)
        product = before if target == "native" else before.with_name("main.mjs")
        command = [product] if target == "native" else ["node", product]
        assert subprocess.check_output(command, text=True).strip() == "42"
        prior = product.read_bytes()
        if target == "js":
            assert all(tag not in prior for tag in (b"nxlib_", b".nxi.o", b"@team/leaf", b"map-1"))
            main.write_text("import { Leaf } from '@team/leaf'; class App { run() { return 0.0; } }")
            run(app, "build", *flags, error="native-only package @team/leaf")
            assert product.read_bytes() == prior
            main.write_text(common)
        run(app, "build", *flags, sdk=isolated, error=error)
        for key, reason in (("naxus-abi-2", "incompatible native target"),
                            ("runtime core-1", "unsupported runtime features"),
                            ("object ", "native object or receipt changed")):
            receipt.write_text(valid.replace(key, key + "9"))
            for args in (("check",), ("build", *flags)):
                failed = run(app, *args, error=reason)
                assert "@team/leaf" in failed.stdout + failed.stderr and not objects(failed)
                assert product.read_bytes() == prior and lock.read_bytes() == pins
            receipt.write_text(valid)
        lock.write_bytes(pins.replace(b"packages example\n", b"packages other\n"))
        run(app, "build", *flags, error="resolved registry mismatch")
        lock.write_bytes(pins)
        lock.write_bytes(pins.replace(b"@team/leaf 1.0.0 ", b"@team/leaf 1.0.1 "))
        run(app, "build", *flags, error="offline missing @team/leaf 1.0.1")
        assert product.read_bytes() == prior
        lock.write_bytes(pins)
        run(app, "build", *flags)
        assert subprocess.check_output(command, text=True).strip() == "42"
        print(profile, target, "unused receipt, runtime, ABI, origin, pin rejected, restored => 42")
    config.write_text(native.replace("[dev-dependencies]", f"[build.{profile}]\noptimization=1\n[dev-dependencies]"))
    abi.write_text(supported)
    (isolated / "runtime/naxus_map.c").unlink()
    run(app, "build", *flags, sdk=isolated, error="missing runtime sources")
    assert lock.read_bytes() == pins
    print(profile, "unused custom-level SDK source mismatch rejected")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        for mode, options in (("debug", ()), ("release", ("--release",))):
            exercise(Path(tmp).resolve() / mode, mode, options)
