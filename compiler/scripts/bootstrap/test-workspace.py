"""Integration tests with an isolated VSA workspace and local registry."""
from pathlib import Path
from publication_fixture import approve
import child_process
import standard_operations
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


def legacy_inputs(binary, tmp):
    alternate = Path(__file__).resolve().parents[2] / "contracts/inputs/alternate"
    app = shutil.copytree(alternate, tmp / "alternate")
    manifest = app / "naxus.toml"

    def reject(*messages, removable=False):
        before = {p: p.read_bytes() for p in app.rglob("*") if p.is_file()}
        outputs = []
        for cmd in ("check", "build"):
            result = subprocess.run([binary, cmd], cwd=app, capture_output=True, text=True, timeout=30)
            assert result.returncode == 1, result
            output = result.stdout + result.stderr
            for message in messages:
                assert message in output, (message, result)
            assert ("remove entry" in output) == removable, result
            assert {p: p.read_bytes() for p in app.rglob("*") if p.is_file()} == before
            outputs.append(output)
        assert outputs[0] == outputs[1], outputs

    reject("entry = other/main.nx", "found main.nx", "relative imports")
    base = 'name="alternate"\nversion="1"\n'
    manifest.write_text(base + 'type="application"\n')
    reject("type = application", "App or @Module")
    manifest.write_text(base + 'entry="main.nx"\n')
    reject("entry = main.nx", removable=True)
    manifest.write_text(base + 'entry="src/main.nx"\n')
    reject("entry = src/main.nx", "found main.nx", "relative imports")
    manifest.write_text(base)
    subprocess.run([binary, "check"], cwd=app, check=True, capture_output=True, timeout=30)
    for target, why in (("native", "remove target"), ("js", "@WebApplication")):
        header = base + f'target="{target}"\ntype="application"\n'
        messages = ("type = application", "unsupported application target " + target, why)
        manifest.write_text(header + 'entry="other/main.nx"\n')
        reject(*messages, "entry = other/main.nx", "found main.nx", "relative imports")
        manifest.write_text(header + 'entry="main.nx"\n')
        reject(*messages, "entry = main.nx", removable=True)
    module = base + 'type="module"\n'
    native = '[target.native]\nsrc="core"\n'
    browser = '[target.js]\nsrc="client"\n'
    manifest.write_text(module)
    reject("type = module", "@Module")
    for block, name in ((native, "core"), (browser, "client")):
        manifest.write_text(base + block)
        reject(name, "standard layout")
    manifest.write_text(module + native.replace("core", "src") + browser.replace("client", "src"))
    reject("type = module", "keep the common sources", "remove [target.native] and [target.js]")
    manifest.write_text(module + native + browser)
    reject("[target.native]", "core", "[target.js]", "client", "preserve both", "common standard API")
    manifest.write_text(module + native + '[target.native.links]\n"db/pg-ffi.nx"="pq"\n')
    reject("[target.native.links]", "db/pg-ffi.nx", "[libraries]", 'default = ["-lpq"]')
    manifest.write_text(header + 'entry="main.nx"\n')
    (app / "src").mkdir()
    (app / "src/main.nx").write_text("class App { run() { return 1.0; } }")
    reject("found main.nx", "found src/main.nx", "relative imports")
    manifest.write_text(base + 'entry="src/main.nx"\n')
    reject("entry = src/main.nx", "found main.nx", "found src/main.nx", "relative imports")
    (app / "main.nx").unlink()
    reject("entry = src/main.nx", removable=True)
    manifest.write_text(base)
    subprocess.run([binary, "check"], cwd=app, check=True, capture_output=True, timeout=30)

    subprocess.run([binary, "new", "fresh"], cwd=tmp, check=True, capture_output=True, timeout=30)
    fresh = tmp / "fresh"
    config = (fresh / "naxus.toml").read_text()
    assert all(key not in config for key in ("type", "target", "entry")), config
    subprocess.run([binary, "check"], cwd=fresh, check=True, timeout=30)
    print("legacy target, alternate entry, combined guidance and new project passed")


def exercise(sdk, root):
    binary = sdk / "bin/naxus"
    app = root / "apps/shop"
    lib = root / "libs/books"
    feature = app / "src/features/order"
    feature.mkdir(parents=True)
    (lib / "src").mkdir(parents=True)
    workspace = root / "naxus.workspace.toml"
    members = '[packages]\nshop="apps/shop"\nbooks="libs/books"\n'
    workspace.write_text(members)
    manifest = app / "naxus.toml"
    base = 'name="shop"\nversion="1"\n[dependencies]\nbooks="workspace:books"\n'
    manifest.write_text(base)
    package = lib / "naxus.toml"
    package.write_text('name="books"\nversion="1.0.0"\n')
    main = app / "src/main.nx"
    main.write_text("""import { Order } from './features/order/order.nx';
class App { constructor(private order: Order) {} run() { return this.order.text(); } }""")
    (feature / "order.nx").write_text("""import { Title } from 'books/title';
class Order { constructor(private title: Title) {} text(): string { return this.title.text(); } }""")
    source = lib / "src/title.nx"

    def title(value):
        source.write_text('class Title { text(): string { return "' + value + '"; } }')

    def call(*args, cwd=root, success=True, exe=binary):
        p = subprocess.run([exe, *args], cwd=cwd, capture_output=True, text=True, timeout=60)
        assert p.returncode >= 0 and (p.returncode == 0) == success, (args, p)
        return p.stdout

    title("one")
    retired = members.replace("[packages]", "[members]")
    workspace.write_text(retired)
    saved = {p: p.read_bytes() for p in (workspace, manifest, package, main, source)}
    for operation in ("check", "build"):
        problem = call("--package", "shop", operation, success=False)
        assert "replace [members] with [packages]" in problem, problem
        assert all(p.read_bytes() == value for p, value in saved.items())
    workspace.write_text(members)
    assert "--package" in call("--help")
    call("--package", "shop", "check")
    call("check", cwd=app, exe=binary.with_name("naxus-compiler"))
    call("build", cwd=app)
    product = root / ".naxus/out/shop/debug/shop"
    assert subprocess.check_output([product]).strip() == b"one"
    call("build", cwd=app)
    title("two")
    changed = call("--package", "shop", "build", "--explain-cache")
    assert "inputs verified" not in changed, changed
    assert subprocess.check_output([product]).strip() == b"two"
    incremental = product.read_bytes()
    call("clean", cwd=app)
    call("build", cwd=app)
    assert product.read_bytes() == incremental
    assert (root / ".naxus/cache/shop/main.ll").exists()
    assert not (app / ".naxus").exists() and not (app / "out").exists()
    moved = root / "libs/other"
    shutil.copytree(lib, moved)
    (moved / "src/title.nx").write_text(source.read_text().replace("two", "other"))
    workspace.write_text(members.replace("libs/books", "libs/other"))
    assert "inputs verified" not in call("build", "--explain-cache", cwd=app)
    assert subprocess.check_output([product]).strip() == b"other"
    workspace.write_text(members)
    call("--package", "unknown", "check", success=False)
    # A member can be built without pm, including when a sibling tool is missing.
    isolated = root.parent / "tools"
    isolated.mkdir()
    for name in ("bin", "lib", "runtime", "packages"):
        if name != "bin":
            (isolated / name).symlink_to(sdk / name)
    (isolated / "bin").mkdir()
    for name in ("naxus", "naxus-compiler"):
        shutil.copy2(sdk / "bin" / name, isolated / "bin" / name)
    standalone = isolated / "bin/naxus"
    call("check", cwd=app, exe=standalone)
    assert "naxus-pm" in call("install", cwd=app, exe=standalone, success=False)
    for invalid in ['extra="../escape"', 'shop="libs/books"', 'extra="apps/shop"']:
        workspace.write_text(members + invalid + "\n")
        call("check", cwd=app, success=False)
    workspace.write_text(members)
    original = package.read_text()
    package.write_text(original + '[dependencies]\nshop="workspace:shop"\n')
    assert "cycle" in call("check", cwd=app, success=False)
    package.write_text(original + '[dev-dependencies]\nabsent="1"\n')
    call("check", cwd=app)
    call("install", cwd=app, success=False)
    package.write_text(original)
    print("VSA member resolution, cycles, storage, incremental and clean products passed")
    registry = root.parent / "registry"
    registry.mkdir()
    identity = registry / ".naxus-registry"
    identity.write_text("local-test\n")
    publish = approve(lib, registry)
    call(*publish, cwd=lib, success=False)
    (registry / "books").mkdir()
    descriptor = root / "naxus.workspace.toml"
    approved = descriptor.read_bytes()
    descriptor.write_bytes(approved + b"\n")
    assert "approved commit" in call(*publish, cwd=lib, success=False)
    assert not list((registry / "books").iterdir())
    descriptor.write_bytes(approved)
    call(*publish, cwd=lib)
    title("three")
    call(*approve(lib, registry), cwd=lib, success=False)
    manifest.write_text(base.replace("workspace:books", "^1.0.0"))
    call("check", cwd=app, success=False)
    install = ("install", "--registry", registry)
    call(*install)
    lock = root / "naxus.lock"
    saved = lock.read_bytes()
    assert b"local-test" in saved and b"books 1.0.0" in saved
    assert not (app / "naxus.lock").exists()
    call("build", cwd=app)
    assert subprocess.check_output([product]).strip() == b"two"
    identity.write_text("other")
    call(*install, cwd=app, success=False)
    identity.write_text("local-test")
    store = root / ".naxus/packages"
    store.rename(root / "saved")
    call("install", cwd=app, success=False)
    call(*install, cwd=app)
    pinned = store / "books/1.0.0/src/title.nx"
    pinned.write_text("changed")
    call("check", cwd=app, success=False)
    call(*install, cwd=app, success=False)
    assert pinned.read_text() == "changed" and lock.read_bytes() == saved
    pinned.write_bytes((registry / "books/1.0.0/src/title.nx").read_bytes())
    registry.rename(root.parent / "offline")
    call("install", cwd=lib)
    assert saved == lock.read_bytes()
    manifest.write_text(base)
    call("build", cwd=app)
    assert subprocess.check_output([product]).strip() == b"three"
    assert not list(root.rglob(".naxus-stage-*"))
    print("local registry assignment, immutable versions, shared lock, offline restore and source switching passed")


def batch(binary, root):
    workspace = root / "naxus.workspace.toml"
    workspace.write_text('[packages]\napp="apps/app"\npeer="apps/peer"\nlib="lib"\ncore="core"\n')
    paths = {"app": "apps/app", "peer": "apps/peer", "lib": "lib", "core": "core"}
    dependencies = {"app": "lib", "peer": "core", "lib": "core"}
    for name, path in paths.items():
        src = root / path / "src"
        src.mkdir(parents=True)
        text = f'name="{name}"\nversion="1"\n'
        if name in dependencies:
            text += f'[dependencies]\nalias="workspace:{dependencies[name]}"\n'
        (src.parent / "naxus.toml").write_text(text)
        (src / "main.nx").write_text("class App { run() { return 0.0; } }")

    def call(*args, cwd=root, code=0):
        result = subprocess.run([binary, *args], cwd=cwd, capture_output=True, text=True, timeout=60)
        assert result.returncode == code, (args, result)
        return result.stdout.splitlines()

    expected = ["core#check", "lib#check", "app#check", "peer#check"]
    assert call("--dry", "check") == expected
    assert call("--dry", "--package", "app...", "check") == expected[:3]
    assert call("--package", "...core", "--dry", "check") == expected
    assert call("--dry", "--package", "lib...", "--package", "...lib", "check") == expected[:3]
    assert call("--dry", "check", cwd=root / "apps") == expected[2:]
    assert call("--dry", "check", cwd=root / "apps/app/src") == ["app#check"]
    assert call("--dry", "--package", "core", "check", cwd=root / "apps") == ["core#check"]
    call("--package", "ghost...", "check", code=1)
    call("--package", "app...", "publish", "--to", "none", code=2)
    call("--dry", "install", code=2)
    assert not (root / ".naxus").exists()
    assert call("check") == expected
    assert call("--package", "...lib", "check") == expected[1:3]
    call("--package", "app...", "build", "--release")
    for name in ("app", "lib", "core"):
        assert (root / f".naxus/out/{name}/release/{name}").is_file()
        assert not (root / paths[name] / ".naxus").exists()
    assert not (root / ".naxus/out/peer").exists()
    bad = root / "core/src/main.nx"
    bad.write_text("class Broken {")
    failed = call("check", code=1)
    assert "core#check" in failed and "lib#check" not in failed, failed
    bad.unlink()
    assert call("--dry", "check") == expected[1:]
    manifest = root / "core/naxus.toml"
    manifest.write_text(manifest.read_text() + '[dependencies]\napp="workspace:app"\n')
    failed = call("build", code=1)
    assert "cycle" in str(failed) and "#build" not in str(failed), failed
    print("workspace scope, aliases, dependency order, dry run, release, cycles and fail-fast passed")


def scoped_types(binary, root):
    (root / "naxus.workspace.toml").write_text('[packages]\napp="app"\none="one"\ntwo="two"\n')
    for name, value in (("one", 1), ("two", 7)):
        lib = root / name / "src"
        lib.mkdir(parents=True)
        (lib.parent / "naxus.toml").write_text(f'name="{name}"\nversion="1"\n')
        (lib / "item.nx").write_text("class Item { value(): int { return " + str(value) + "; } }")
        (lib / (name + ".nx")).write_text(
            "import { Item } from './item.nx'; class " + name.title() +
            " { constructor(private item: Item) {} value(): int { return this.item.value(); } }")
    src = root / "app/src"
    src.mkdir(parents=True)
    (src.parent / "naxus.toml").write_text(
        'name="app"\nversion="1"\n[dependencies]\none="workspace:one"\ntwo="workspace:two"\n')
    main = src / "main.nx"
    main.write_text("""import { One } from 'one/one'; import { Two } from 'two/two';
class App {
  constructor(private one: One, private two: Two) {}
  run() { return double(this.one.value() * 10 + this.two.value()); }
}""")

    def check(*args, status=0):
        result = subprocess.run([binary, *args], cwd=src.parent, capture_output=True, timeout=60)
        assert result.returncode == status, result
        return result.stdout + result.stderr

    for flags in ([], ["--release"]):
        check("run", *flags, status=17)
    main.write_text("import { Item } from 'one/item'; import { Item } from 'two/item'; class App { run() { return 0.0; } }")
    assert b"ambiguous import" in check("check", status=1)
    (src / "other").mkdir()
    for folder in [src, src / "other"]:
        (folder / "item.nx").write_text("class Item {}")
    main.write_text("import { Item } from './item.nx'; import { Item } from './other/item.nx'; class App { run() { return 0.0; } }")
    assert b"duplicate" in check("check", status=1)
    print("package-local type identity, ambiguous imports and duplicate declarations passed")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[3]
    with TemporaryDirectory() as tmp:
        legacy_inputs(Path(sys.argv[1]).resolve() / "bin/naxus", Path(tmp).resolve())
    child_process.boundaries(root)
    standard_operations.boundaries(root, Path(sys.argv[1]).resolve())
    child_process.check(Path(sys.argv[1]).resolve())
    standard_operations.check(Path(sys.argv[1]).resolve())
    with TemporaryDirectory() as tmp:
        batch(Path(sys.argv[1]).resolve() / "bin/naxus", Path(tmp).resolve())
    with TemporaryDirectory() as tmp:
        scoped_types(Path(sys.argv[1]).resolve() / "bin/naxus", Path(tmp).resolve())
    with TemporaryDirectory() as tmp:
        exercise(Path(sys.argv[1]).resolve(), Path(tmp).resolve() / "workspace")
