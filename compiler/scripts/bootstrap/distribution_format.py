"""Exercise the actual SDK and local registry. Supply a pre-change SDK for a two-way comparison."""
from hashlib import sha256
from pathlib import Path
from publication_fixture import approve
import runpy
import shutil
import sys
from tempfile import TemporaryDirectory

fixture = runpy.run_path(str(Path(__file__).with_name("test-public-conditions.py")))
run, write, client = (fixture[k] for k in ("run", "write", "client"))
platform, app = fixture["PLATFORM"], fixture["APP"]
api = "import { ApiApplication } from '@naxus/app';\n" + app.replace("class App", "@ApiApplication() class App")
restricted = "@Available(ApplicationKind.Api) "
all_kinds = "@Available(Web, Api, Desktop, Cli)"
message = "NX2613 public definition mismatch"


def snapshot(*paths):
    return {p: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
            for path in paths for p in ([path] if path.is_file() else path.rglob("*")) if p.is_file()}


def registry(root):
    write(root / ".naxus-registry", "local-format\n")
    (root / "tickets").mkdir()
    return root


def author(lib, limit, version="1.0.0", source=False):
    write(lib / "naxus.toml", f'name="tickets"\nversion="{version}"\n')
    write(lib / "src/main.nx", fixture["ENTRY"])
    write(lib / "src/ticket.nx", platform + limit + "struct Ticket { value: int; }\n")
    write(lib / "src/reader.nx", (fixture["EXTRA"] if source else "") + platform +
          "import { Ticket } from './ticket.nx';\n" + limit +
          "class Reader { make(): int { " + fixture["DIRECT"] + " } }\n")
    return lib


def publish(sdk, lib, store, version="1.0.0", legacy=False):
    run(sdk, lib, "build")
    args = ("publish", "--to", store) if legacy else approve(lib, store)
    run(sdk, lib, *args)
    return store / f"tickets/{version}/tickets.nxi"


def reject(sdk, project, *args, reason=""):
    out = run(sdk, project, *args, error=message)
    assert "tickets" in out and "rebuild" in out.lower() and reason in out, out


def accepted(sdk, project, limit):
    for flags in ([], ["--release"]):
        write(project / "src/main.nx", api)
        assert run(sdk, project, "run", *flags) == "42"
        write(project / "src/main.nx", app)
        if limit:
            before = snapshot(project / "out")
            run(sdk, project, "build", *flags, error="unavailable dependency Cli -> tickets/Reader")
            assert before == snapshot(project / "out")
        else:
            assert run(sdk, project, "run", *flags) == "42"


def cross(sdk, old, root, limit, source):
    lib = author(root / "lib", limit, source=source)
    store = registry(root / "current")
    target = publish(sdk, lib, store)
    assert target.with_suffix(".nxi.o").exists() != source
    assert target.read_text().startswith("// Naxus public definitions nxi-3\n")
    project = root / "app"
    client(project, "1")
    run(sdk, project, "install", "--registry", store)
    accepted(sdk, project, limit)
    if old:
        other = root / "old"
        client(other, "1")
        versions = (old / "runtime/naxus_native_abi.txt").read_text().splitlines()
        assert "nxi-1" in versions or "nxi-2" in versions
        diagnostic = message if "nxi-1" in versions else "incompatible distribution format"
        run(old, other, "install", "--registry", store, error=diagnostic)
        assert not (other / "naxus.lock").exists()
        run(old, project, "check", error=diagnostic)
        previous = registry(root / "previous")
        legacy = author(root / "legacy", limit, source=source)
        prior = publish(old, legacy, previous, legacy="nxi-1" in versions)
        assert prior.with_suffix(".nxi.o").exists() != source
        run(old, other, "install", "--registry", previous)
        accepted(old, other, limit)
        held = (other / "naxus.lock", other / ".naxus/packages", other / "out")
        before = snapshot(*held)
        for command in ("install", "check", "build", "run"):
            reject(sdk, other, command, reason="incompatible distribution format")
            assert before == snapshot(*held)
        fresh = root / "fresh"
        client(fresh, "1")
        reject(sdk, fresh, "install", "--registry", previous, reason="incompatible distribution format")
        assert not (fresh / "naxus.lock").exists()
        restored = registry(root / "restored")
        # The old definition remains on disk. Only the freshly built set can pass.
        before = snapshot(legacy / "out")
        run(sdk, legacy, *approve(legacy, restored))
        assert before == snapshot(legacy / "out")
        assert (restored / "tickets/1.0.0/tickets.nxi").read_text().startswith("// Naxus public definitions nxi-3")
        author(legacy, limit, "1.0.1", source)
        publish(sdk, legacy, restored, "1.0.1")
        run(sdk, other, "update", "--registry", restored)
        assert "tickets 1.0.1 " in (other / "naxus.lock").read_text()
        accepted(sdk, other, limit)
    print("source" if source else "native", "Api" if limit else "all", "crossed" if old else "current")


def failures(sdk, root, limit):
    store = registry(root / "registry")
    good = publish(sdk, author(root / "lib", limit), store)
    project = root / "client"
    client(project, "1", api)
    run(sdk, project, "install", "--registry", store)
    assert run(sdk, project, "run") == "42"
    held = (project / "naxus.lock", project / ".naxus/packages", project / "out")
    before = snapshot(*held)
    lib = author(root / "next", limit, "1.0.1")
    write(lib / "src/reader.nx", (lib / "src/reader.nx").read_text().replace("42", "43"))
    target = publish(sdk, lib, store, "1.0.1")
    obj = target.with_suffix(".nxi.o")
    record = target.with_suffix(".nxi.inputs")
    body, inputs = target.read_text(), record.read_text()
    assert "naxus-native-v4 " in inputs and "nxi-3 naxus-abi-2" in inputs
    assert "make(): int; // " + ("@Available(Api)" if limit else all_kinds) in body
    # A valid old receipt for the old object hash cannot be accepted as a
    # dependency-free, unrestricted unit. Vary the two headers independently.
    first = inputs.splitlines()[0].replace("interface-v3", "interface-v1")
    v1 = first + "\nnaxus-native-v1 arm64-apple-macos " + sha256(obj.read_bytes()).hexdigest() + "\n"
    v2 = inputs.replace("interface-v3", "interface-v1").replace("native-v4", "native-v2").replace("nxi-3", "nxi-1")
    previous = (inputs.replace("interface-v3", "interface-v2").replace("native-v4", "native-v3")
                .replace("nxi-3", "nxi-2").replace("naxus-abi-2", "naxus-abi-1"))
    mutations = [
        (record, previous), (record, inputs.replace("naxus-abi-2", "naxus-abi-1")),
        (record, inputs.replace("native-v4", "native-v3")), (record, inputs.replace("nxi-3", "nxi-2")),
        (record, inputs.replace("interface-v3", "interface-v2")),
        (target, body.replace(" nxi-3", " nxi-2")),
        (record, v1), (record, v2), (record, inputs.replace("native-v4", "native-v1")),
        (record, inputs.replace("native-v4", "native-v2")), (record, inputs.replace("nxi-3", "nxi-1")),
        (record, inputs.replace("interface-v3", "interface-v1")),
        (target, body.replace(" nxi-3", "")), (target, body.replace(" nxi-3", " nxi-1")),
        (target, body.splitlines(keepends=True)[0]),  # A header alone never means an empty module.
        (obj, good.with_suffix(".nxi.o").read_bytes()),
        *[(path, None) for path in (record, obj, target)],
    ]
    # Make even a correctly hashed pair fail for omitted restriction data.
    for prefix in ("@Available(", "// declared ", "// inherited ", "// inferred ", "  make("):
        line, = (s for s in body.splitlines() if s.startswith(prefix))
        change = line.split(" // ")[0] + "\n" if prefix == "  make(" else ""
        mutations.append((target, body.replace(line + "\n", change)))
    via = root / "via"
    write(store / "parent/1.0.0/naxus.toml", 'name="parent"\nversion="1.0.0"\n[dependencies]\ntickets="1"\n')
    write(store / "parent/1.0.0/src/main.nx", "class Parent {}\n")
    write(via / "naxus.toml", 'name="demo"\nversion="1"\n[dependencies]\nparent="1"\n')
    record.chmod(0o644)
    for path, value in mutations:
        original = path.read_bytes()
        path.chmod(0o644)
        if value is None:
            path.unlink()
        elif isinstance(value, bytes):
            path.write_bytes(value)
        else:
            assert value != original.decode()
            path.write_text(value)
        if path == target and value is not None:
            record.chmod(0o644)
            changed = inputs.replace(sha256(original).hexdigest(), sha256(path.read_bytes()).hexdigest())
            prefix = changed.split("\nseal ")[0] + "\n"
            record.write_text(prefix + "seal " + sha256(prefix.encode()).hexdigest() + "\n")
        reject(sdk, project, "update", "--registry", store)
        reject(sdk, via, "install", "--registry", store)
        assert not (via / "naxus.lock").exists() and not (via / ".naxus/packages").exists()
        assert before == snapshot(*held)
        path.write_bytes(original)
        record.write_text(inputs)
    assert run(sdk, project, "run") == "42"
    run(sdk, project, "update", "--registry", store)
    assert run(sdk, project, "run") == "43"
    output = lib / "out/debug/tickets.nxi"
    original = snapshot(lib / "out")
    for i, missing in enumerate((("",), (".o",), (".inputs",), (".sources",), ("", ".o", ".inputs"))):
        paths = [output.with_name(output.name + suffix) for suffix in missing]
        for path in paths:
            path.rename(lib / path.name)
        pending = registry(root / f"pending{i}")
        run(sdk, lib, *approve(lib, pending))
        assert (pending / "tickets/1.0.1/tickets.nxi.inputs").read_bytes() == record.read_bytes()
        for path in paths:
            (lib / path.name).rename(path)
    assert original == snapshot(lib / "out")
    assert not list(root.rglob(".naxus-stage-*"))
    print(len(mutations), "bad updates and transitive installs rejected, pinned outputs preserved and restored")


def exercise(sdk, old=None):
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        for limit in ("", restricted):
            case = root / ("api" if limit else "all")
            for source in (False, True):
                cross(sdk, old, case / str(source), limit, source)
            failures(sdk, case / "broken", limit)
        lib = root / "empty"
        write(lib / "naxus.toml", fixture["VERSION"])
        write(lib / "src/main.nx", "import { Module } from '@naxus/app'; @Module({ exports: [] }) class Library {}\n")
        store = registry(root / "empty-registry")
        target = publish(sdk, lib, store)
        assert target.read_text() == "// Naxus public definitions nxi-3\n// exports none\n"
        project = root / "empty-client"
        client(project, "1", "class App { run() { return 0.0; } }\n")
        run(sdk, project, "install", "--registry", store)
        run(sdk, project, "check")
        lib = author(root / "missing", restricted)
        reader = lib / "src/reader.nx"
        write(reader, reader.read_text().replace(restricted, ""))
        store = registry(root / "missing-registry")
        for args in (("build",), approve(lib, store)):
            run(sdk, lib, *args, error="missing @Available")
            assert not list(store.glob("tickets/*")) and not list(lib.rglob("*.nxi*"))


if __name__ == "__main__":
    exercise(*(Path(p).resolve() for p in sys.argv[1:]))
