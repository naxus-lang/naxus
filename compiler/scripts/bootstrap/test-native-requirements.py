"""Verify resolved external package pins, native requirements and transitive linking."""
from pathlib import Path
from publication_fixture import approve
import os
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from distribution_format import exercise

SDK = Path(sys.argv[1]).resolve()


def run(folder, *args, error=None, sdk=SDK):
    p = subprocess.run([sdk / "bin/naxus", *args], cwd=folder, capture_output=True,
                       env=dict(os.environ, NAXUS_SDK=str(sdk)), text=True, timeout=60)
    if error:
        assert p.returncode == 1 and error in p.stdout + p.stderr, p
    else:
        assert p.returncode == 0, p
    return p.stdout


def project(folder, name, extra="", version="1.0.0"):
    (folder / "src").mkdir(parents=True)
    (folder / "naxus.toml").write_text(f'name="{name}"\nversion="{version}"\n' + extra)
    return folder


def library(folder, name, dep="", extra="", version="1.0.0", value=40):
    cls = name.title()
    if dep:
        extra += f'[dependencies]\n{dep}="1"\n'
        body = (f"import {{ {dep.title()} }} from '{dep}';\n"
                f"class {cls} {{ constructor(private item: {dep.title()}) {{}} "
                "value(): int { return this.item.value() + 1; } }")
    else:
        body = ('class Leaf { value(): int { let m = new Map<string, int> {}; '
                f'm.set("item", {value}); return m["item"]; }} }}')
    project(folder, name, extra, version)
    (folder / f"src/{name}.nx").write_text(body + "\n")
    (folder / "src/main.nx").write_text(
        "import { Module } from '@naxus/app';\n"
        f"import {{ {cls} }} from './{name}.nx';\n"
        f"@Module({{ exports: [{cls}] }}) class Library {{}}\n")
    if dep:
        run(folder, "install", "--registry", registry)
    run(folder, "build")
    inputs = (folder / f"out/debug/{name}.nxi.inputs").read_text()
    assert str(root) not in inputs and "naxus-native-v3 " in inputs, inputs
    return inputs


def publish(folder, dest, name, version="1.0.0"):
    run(folder, *approve(folder, dest))
    assert {p.name for p in (dest / name / version).iterdir()} == {
        "naxus.toml", name + ".nxi", name + ".nxi.o", name + ".nxi.inputs"}


def client(folder):
    project(folder, "demo", '[dependencies]\ntop="1"\n')
    (folder / "src/main.nx").write_text(
        "import { Top } from 'top'; class App { constructor(private top: Top) {} "
        "run() { console.log(this.top.value()); return 0.0; } }\n")
    return folder


with TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    registry = root / "registry"
    for name in ("leaf", "mid", "top", "stale"):
        (registry / name).mkdir(parents=True)
    (registry / ".naxus-registry").write_text("abireg\n")
    project(registry / "devkit/1.0.0", "devkit")
    (registry / "devkit/1.0.0/src/main.nx").write_text("class Dev {}\n")
    inputs = library(root / "leaf", "leaf")
    assert "runtime core-1 map-1\n" in inputs, inputs
    publish(root / "leaf", registry, "leaf")
    mid = root / "mid"
    inputs = library(mid, "mid", "leaf", '[build.debug]\noptimization=1\n[dev-dependencies]\ndevkit="1"\n')
    assert "build debug O1\nruntime core-1\ndependency link leaf 1.0.0 " in inputs, inputs
    assert "registry abireg\n" in inputs
    assert "devkit" not in inputs
    project(registry / "devkit/1.1.0", "devkit", version="1.1.0")
    (registry / "devkit/1.1.0/src/main.nx").write_text("class Changed {}\n")
    run(mid, "update", "--registry", registry)
    assert "devkit 1.1.0 " in (mid / "naxus.lock").read_text()
    publish(mid, registry, "mid")
    # The same short name under another scope is a separate normal dependency.
    # It must be checked but not linked when the package never calls it.
    shutil.copytree(registry / "leaf/1.0.0", registry / "@team/leaf/1.0.0")
    top = root / "top"
    library(top, "top", "mid")
    with (top / "naxus.toml").open("a") as manifest:
        manifest.write('"@team/leaf"="1"\n')
    run(top, "install", "--registry", registry)
    run(top, "build")
    inputs = (top / "out/debug/top.nxi.inputs").read_text()
    assert "dependency check @team/leaf 1.0.0 " in inputs, inputs
    assert "dependency link mid 1.0.0 " in inputs, inputs
    publish(top, registry, "top")
    stale = root / "stale"
    library(stale, "stale", "leaf")
    library(root / "new", "leaf", version="1.1.0", value=50)
    publish(root / "new", registry, "leaf", "1.1.0")
    lock = stale / "naxus.lock"
    prior = lock.read_bytes()
    run(stale, "update", "--registry", registry)
    current = lock.read_bytes()
    assert current != prior
    lock.unlink()
    unpinned = approve(stale, registry)
    lock.write_bytes(current)
    run(stale, *unpinned, error="missing lock")
    assert not (registry / "stale/1.0.0").exists()
    old = (stale / "out/debug/stale.nxi.inputs").read_text()
    assert "dependency link leaf 1.0.0 " in old
    pinned = approve(stale, registry)
    lock.write_bytes(prior)
    run(stale, *pinned)
    assert lock.read_bytes() == prior
    lock.write_bytes(current)
    assert "dependency link leaf 1.1.0 " in (registry / "stale/1.0.0/stale.nxi.inputs").read_text()
    assert old == (stale / "out/debug/stale.nxi.inputs").read_text()

    # The latest version satisfies the declared range but not the compiled dependency.
    app = client(root / "client")
    run(app, "install", "--registry", registry)
    lock = app / "naxus.lock"
    pins = lock.read_text()
    assert "\nleaf 1.0.0 " in pins and "@team/leaf 1.0.0 " in pins and "devkit" not in pins, pins
    run(app, "check")
    for flags in ((), ("--release",)):
        assert run(app, "run", *flags).strip().endswith("42")
    exe = app / "out/debug/demo"
    prior = exe.read_bytes()
    changed = next(s for s in (stale / "naxus.lock").read_text().splitlines() if s.startswith("leaf "))
    assert changed.startswith("leaf 1.1.0 ")
    shutil.copytree(registry / "leaf/1.1.0", app / ".naxus/packages/leaf/1.1.0")
    lock.write_text("\n".join(changed if s.startswith("leaf ") else s for s in pins.split("\n")))
    for command in ("check", "build"):
        run(app, command, error="resolved dependency mismatch")
        assert exe.read_bytes() == prior and changed in lock.read_text()
    lock.write_text(pins)

    alternate = root / "alternate"
    shutil.copytree(registry, alternate)
    fresh = client(root / "fresh")
    (alternate / ".naxus-registry").write_text("otherreg\n")
    run(fresh, "install", "--registry", alternate, error="resolved registry mismatch")
    assert not (fresh / "naxus.lock").exists()
    (alternate / ".naxus-registry").write_text("abireg\n")
    shutil.rmtree(alternate / "leaf/1.0.0")
    run(fresh, "install", "--registry", alternate, error="resolved dependency mismatch")
    assert not (fresh / "naxus.lock").exists()
    # A different implementation under the same name and version must also fail.
    library(root / "other", "leaf", value=41)
    publish(root / "other", alternate, "leaf")
    run(fresh, "install", "--registry", alternate, error="resolved dependency mismatch")
    assert not (fresh / "naxus.lock").exists()

    receipt = registry / "top/1.0.0/top.nxi.inputs"
    original = receipt.read_text()
    for key, error in (("arm64-apple-macos", "incompatible native target"),
                       ("darwin-macos11", "incompatible native target"),
                       ("nxi-2", "incompatible native target"), ("naxus-abi-1", "incompatible native target"),
                       ("runtime core-1", "unsupported runtime features"),
                       ("build release O2", "incompatible build settings"),
                       ("dependency link", "native object or receipt changed")):
        assert key in original
        receipt.write_text(original.replace(key, key + "9"))
        run(app, "update", "--registry", registry, error=error)
        assert lock.read_text() == pins and exe.read_bytes() == prior
    receipt.write_text(original)

    isolated = root / "sdk"
    shutil.copytree(SDK, isolated)
    abi = isolated / "runtime/naxus_native_abi.txt"
    supported = abi.read_text()
    for missing in ("map-1", "naxus-abi-1"):
        abi.write_text(supported.replace(missing + "\n", ""))
        message = "unsupported SDK requirement " + missing
        run(app, "check", sdk=isolated, error=message)
        run(fresh, "install", "--registry", registry, sdk=isolated, error=message)
        assert lock.read_text() == pins and not (fresh / "naxus.lock").exists()
    abi.write_text(supported + "extra-1\n")
    custom = client(root / "custom")
    with (custom / "naxus.toml").open("a") as manifest:
        manifest.write("[build.debug]\noptimization=1\n")
    run(custom, "install", "--registry", registry, sdk=isolated)
    source = isolated / "runtime/naxus_map.c"
    source.rename(source.with_suffix(".bak"))
    run(custom, "build", sdk=isolated, error="missing runtime sources")
    source.with_suffix(".bak").rename(source)
    assert run(custom, "run", sdk=isolated).strip().endswith("42")
    for archive in (isolated / "lib").glob("libnaxus_core*.a"):
        archive.unlink()
    fallback = client(root / "fallback")
    run(fallback, "install", "--registry", registry, sdk=isolated)
    assert run(fallback, "run", "--release", sdk=isolated).strip().endswith("42")
    (isolated / "runtime/naxus_map.c").unlink()
    run(fallback, "check", sdk=isolated, error="missing release runtime")
    print("native package dependencies, ABI and runtime requirements passed")

exercise(SDK)
