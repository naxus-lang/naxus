"""Publication boundaries, exercised through the real CLI and disposable registries."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import shutil
import subprocess
import sys

from publication_fixture import approve


def invoke(sdk, project, *args, code=0, env=None):
    p = subprocess.run([sdk / "bin/naxus", *args], cwd=project, env=env,
                       capture_output=True, timeout=45, text=True)
    assert p.returncode == code, p
    return p.stdout + p.stderr


def author(lib, layout):
    src = lib / layout
    (src / "catalog").mkdir(parents=True)
    (src / "items").mkdir()
    (src / "items/.keep").touch()
    (lib / "naxus.toml").write_text('name="books"\nversion="1.0.0"\n')
    (src / "main.nx").write_text("import { Module } from '@naxus/app';\n"
        "import { Reader } from './reader.nx';\n@Module({ exports: [Reader] }) class Library {}\n")
    (src / "reader.nx").write_text("import * from './items';\nimport { Book } from './catalog/book.nx';\n"
        "class Reader { constructor(private book: Book) {} value(): int { return this.book.value(); } }\n")
    book = src / "catalog/book.nx"
    book.write_text("class Book { value(): int { return 42; } }\n")
    return book, src / "items/book.nx"


def consumer(sdk, app, dest, answer):
    (app / "src").mkdir(parents=True)
    (app / "naxus.toml").write_text('name="demo"\nversion="1"\n[dependencies]\nbooks="1"\n')
    (app / "src/main.nx").write_text("import { Reader } from 'books';\n"
        "class App { constructor(private r: Reader) {} run() { console.log(this.r.value()); return 0.0; } }\n")
    invoke(sdk, app, "install", "--registry", dest)
    for flags in ((), ("--release",)):
        assert invoke(sdk, app, "run", *flags).strip() == str(answer)


def snapshot(root):
    return {p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


def registered_files(dest, server, version):
    if server:
        index = server.data[f"/v1/books/{version}/files"].decode()
        return {name: server.data["/v1/books/blobs/" + key]
                for key, name in (row.split() for row in index.splitlines())}
    return {p.name: p.read_bytes() for p in (dest / "books" / version).iterdir()}


def clean_copy(lib, control):
    shutil.copytree(lib, control, ignore=shutil.ignore_patterns("out", ".git", ".naxus"))
    return control


def wildcard_changes(book, added):
    extra = added.with_name("extra.nx")
    other = added.with_name("other.nx")
    # Each edit has its own commit. A valid rename must also rename the class.
    return [
        ("first-member", lambda: extra.write_text("class Extra { value(): int { return 23; } }\n")),
        ("second-member", lambda: other.write_text("class Other {}\n")),
        ("rename", lambda: extra.rename(added.with_name("renamed.nx"))),
        ("delete", other.unlink),
        ("test", lambda: added.with_suffix(".test.nx").write_text("invalid test only")),
        ("spec", lambda: added.with_suffix(".spec.nx").write_text("invalid spec only")),
        ("implementation", lambda: book.write_text(book.read_text().replace("42", "43"))),
    ]


def retained_builds(sdk, lib, version):
    # A different manifest alone could make a stale receipt look fresh.
    (lib / "naxus.toml").write_text(f'name="books"\nversion="{version}"\n')
    for flags in ((), ("--release",)):
        invoke(sdk, lib, "build", *flags)
    outputs = snapshot(lib / "out")
    for profile in ("debug", "release"):
        assert Path(profile, "books.nxi.o") in outputs
    return outputs


def registry_state(dest, server):
    if server:
        return dict(server.data)
    # Include empty version directories as well as the files and their timestamps.
    return snapshot(dest), set((dest / "books").iterdir())


def check_rejection(sdk, lib, dest, env, server, request, diagnostic, outputs, code=1):
    previous = registry_state(dest, server)
    report = invoke(sdk, lib, *request, code=code, env=env)
    assert diagnostic in report, report
    assert registry_state(dest, server) == previous, diagnostic
    assert not subprocess.check_output(["git", "tag"], cwd=lib)
    assert outputs == snapshot(lib / "out")


def reject_stale(sdk, lib, dest, env, server, book, added):
    retained_builds(sdk, lib, "1.0.0")
    first = approve(lib, dest, "first")
    invoke(sdk, lib, *first, env=env)
    previous = registry_state(dest, server)
    outputs = retained_builds(sdk, lib, "1.0.1")

    def reject(request, diagnostic, code=1):
        check_rejection(sdk, lib, dest, env, server, request, diagnostic, outputs, code)

    added.write_text(book.read_text())
    broken = approve(lib, dest, "duplicate")
    duplicate = "duplicate\nBook"
    for project in (lib, clean_copy(lib, lib.with_name(lib.name + "-broken"))):
        for flags in ((), ("--release",)):
            report = invoke(sdk, project, "build", *flags, code=1)
            assert duplicate in report, report
    reject(("publish", "--to", dest), "--commit", code=2)
    reject(first, "approved commit")
    reject(broken, duplicate)
    added.unlink()
    # Fixing the working tree cannot rescue the still-broken commit.
    reject(broken, duplicate)
    approved = approve(lib, dest, "empty")
    manifest = lib / "naxus.toml"
    original = manifest.read_text()
    manifest.write_text(original.replace("1.0.1", "1.0.9"))
    reject(approved, "manifest differs")
    manifest.write_text(original)
    assert registry_state(dest, server) == previous
    return outputs


def check_publication(lib, control, published, case):
    release = Path("out/release")
    receipt = release / "books.nxi.inputs"
    _, old_manifest, old_inputs, old_api = (lib / receipt).read_bytes().splitlines()[0].split()
    _, manifest, inputs, api = (control / receipt).read_bytes().splitlines()[0].split()
    assert (manifest, api) == (old_manifest, old_api), case
    if case in ("test", "spec"):
        assert inputs == old_inputs, case
    else:
        assert inputs != old_inputs, case
    artifacts = ("books.nxi", "books.nxi.inputs", "books.nxi.o")
    assert set(published) == {"naxus.toml", *artifacts}, case
    assert published["naxus.toml"] == (control / "naxus.toml").read_bytes()
    for name in artifacts:
        assert published[name] == (control / release / name).read_bytes(), (case, name)


def stale(sdk, root, dest, env, server=None):
    for layout in ("", "src"):
        if server:
            server.data = {"/v1/id": b"fixture\n"}
        else:
            dest = root / ("registry-" + layout)
            (dest / "books").mkdir(parents=True)
            (dest / ".naxus-registry").write_text("fixture\n")
        lib = root / ("lib-" + layout)
        book, added = author(lib, layout)
        outputs = reject_stale(sdk, lib, dest, env, server, book, added)
        previous = root / ("previous-" + layout)
        consumer(sdk, previous, dest, 42)
        pinned = (previous / "naxus.lock").read_bytes()
        assert b"books 1.0.0 " in pinned
        for patch, (case, edit) in enumerate(wildcard_changes(book, added), 1):
            version = f"1.0.{patch}"
            if patch > 1:
                outputs = retained_builds(sdk, lib, version)
            changed = edit()
            if case == "rename":
                invalid = approve(lib, dest, "filename-only")
                check_rejection(sdk, lib, dest, env, server, invalid, "renamed.nx\nRenamed", outputs)
                changed.write_text(changed.read_text().replace("Extra", "Renamed"))
            selected = approve(lib, dest, case)
            control = clean_copy(lib, root / f"clean-{layout}-{case}")
            invoke(sdk, control, "build", "--release")
            if case == "implementation":
                # Old outputs are 42, the approved commit is 43 and the working tree is 44.
                book.write_text(book.read_text().replace("43", "44"))
            invoke(sdk, lib, *selected, env=env)
            assert outputs == snapshot(lib / "out")
            check_publication(lib, control, registered_files(dest, server, version), case)
            print("fresh wildcard", layout or "flat", "HTTP" if server else "local", case, version)

        assert not subprocess.check_output(["git", "tag"], cwd=lib)
        app = root / ("client-" + layout)
        consumer(sdk, app, dest, 43)
        assert f"books {version} " in (app / "naxus.lock").read_text()
        assert invoke(sdk, previous, "run", "--release").strip() == "42"
        assert (previous / "naxus.lock").read_bytes() == pinned
        assert not list(root.rglob(".naxus-stage-*"))


# Mutate only the handoff after a successful, unmodified compiler run.
# No test flag or alternate producer is linked into the SDK.
OBSERVER = """from pathlib import Path
import os, shutil, subprocess, sys
stage = Path(sys.argv[2])
assert sys.argv[1] == 'package-build'
compiler = Path(os.environ['REAL_COMPILER'])
subprocess.run([compiler, *sys.argv[1:]], check=True, env=dict(os.environ, NAXUS_SDK=str(compiler.parents[1])))
proof = stage / 'proof'
result = stage / 'result'
fault = os.environ['FAULT']
marker = Path(os.environ['MARKER'])
marker.write_text(fault)
if fault in ('commit', 'run', 'invocation', 'package', 'version', 'tree', 'target'):
    columns = proof.read_text().split(' ')
    column = ('commit', 'run', 'invocation', 'package', 'version', 'tree', 'target').index(fault)
    columns[column] = 'wrong'
    proof.write_text(' '.join(columns))
elif fault == 'interrupted':
    sys.exit(9)
elif fault == 'proof':
    proof.unlink()
elif fault == 'extra':
    (result / 'books.nxi.sources').touch()
elif fault == 'format':
    (result / 'books.nxi.inputs').write_text('naxus-source-interface-v1')
elif fault == 'save':
    shutil.copytree(result, marker.parent / 'prior')
    shutil.copy(proof, marker.parent / 'prior-proof')
    sys.exit(9)
elif fault in ('pair', 'replay'):
    shutil.rmtree(result)
    shutil.copytree(marker.parent / 'prior', result)
    if fault == 'replay':
        shutil.copy(marker.parent / 'prior-proof', proof)
else:
    (result / fault).unlink()
"""


def mixed(sdk, root, dest, env, server=None):
    if server:
        server.data = {"/v1/id": b"fixture\n"}
    else:
        dest = root / "registry"
        (dest / "books").mkdir(parents=True)
        (dest / ".naxus-registry").write_text("fixture\n")
    lib = root / "author"
    book, _ = author(lib, "src")
    invoke(sdk, lib, *approve(lib, dest), env=env)
    previous = dict(server.data) if server else snapshot(dest)
    manifest = lib / "naxus.toml"
    manifest.write_text('name="books"\nversion="1.1.0"\ntype="module"\n'
                        '[target.native]\nsrc="src"\n[target.js]\nsrc="js"\n')
    assert "all package targets" in invoke(sdk, lib, *approve(lib, dest), code=1, env=env)
    manifest.write_text(manifest.read_text().split("[target.js]")[0])
    shadow = root / "sdk"
    (shadow / "bin").mkdir(parents=True)
    for name in ("runtime", "lib", "packages"):
        (shadow / name).symlink_to(sdk / name)
    shutil.copy(sdk / "bin/naxus-pm", shadow / "bin")
    observer = shadow / "bin/naxus-compiler"
    observer.write_text("#!" + sys.executable + "\n" + OBSERVER)
    observer.chmod(0o700)
    marker = root / "marker"
    context = dict(env, NAXUS_SDK=str(shadow), REAL_COMPILER=str(sdk / "bin/naxus-compiler"), MARKER=str(marker))
    request = approve(lib, dest, "attempt")
    for fault in ("save", "replay", "pair", "interrupted", "proof", "commit", "run", "invocation",
                  "package", "version", "tree", "target", "naxus.toml", "books.nxi", "books.nxi.o",
                  "books.nxi.inputs", "extra", "format"):
        if fault == "pair":
            book.write_text(book.read_text().replace("42", "43"))
            request = approve(lib, dest, "attempt")
        report = invoke(sdk, lib, *request, env=dict(context, FAULT=fault), code=1)
        assert marker.is_file() and marker.read_text() == fault, report
        if fault == "format":
            assert "incompatible distribution format" in report, report
        assert previous == (server.data if server else snapshot(dest))
    if server:
        server.interrupt = "/v1/books/1.1.0/files"
        invoke(sdk, lib, *request, env=env, code=1)
        assert server.interrupt is None and "/v1/books/1.1.0/files" not in server.data
        assert all(server.data[k] == v for k, v in previous.items())
    # Two concurrent attempts, one final publication and no replacement.
    commands = [[sdk / "bin/naxus", *request[:-1], run] for run in ("race-a", "race-b")]
    children = [subprocess.Popen(cmd, cwd=lib, env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT) for cmd in commands]
    logs = [p.communicate(timeout=60) for p in children]
    assert sorted(p.returncode for p in children) == [0, 1], logs
    current = dict(server.data) if server else snapshot(dest)
    invoke(sdk, lib, *request, code=1, env=env)
    assert current == (server.data if server else snapshot(dest))
    if server:
        assert server.data["/v1/books/versions"] == b"1.0.0\n1.1.0\n"
    else:
        assert all(current[k] == v for k, v in previous.items())
    consumer(sdk, root / "client", dest, 43)
    print("18 invalid handoffs and competing publishers", "HTTP" if server else "local")


def source_pair(sdk, root, dest, env, server):
    server.data = {"/v1/id": b"fixture\n"}
    lib = root / "lib"
    book, _ = author(lib, "src")
    book.write_text("import { Get } from '@naxus/http';\n" + book.read_text())
    invoke(sdk, lib, *approve(lib, dest), env=env)
    assert not (lib / ".naxus").exists()
    path = "/v1/books/1.0.0/files"
    saved = server.data[path]
    assert b" books.nxi\n" in saved and b" books.nxi.inputs\n" in saved
    assert b" books.nxi.o\n" not in saved and b"- src\n" in saved
    consumer(sdk, root / "app", dest, 42)
    server.data[path] = b"".join(row for row in saved.splitlines(True) if not row.endswith(b" books.nxi.inputs\n"))
    fresh = root / "fresh"
    fresh.mkdir()
    shutil.copy(root / "app/naxus.toml", fresh)
    invoke(sdk, fresh, "install", "--registry", dest, code=1)
    assert not (fresh / "naxus.lock").exists()
    print("HTTP source and interface pair required")


def exercise_publication(sdk, server):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        url = f"http://127.0.0.1:{server.server_port}"
        env = dict(os.environ, NAXUS_REGISTRY_URL=url, NAXUS_REGISTRY_TOKEN="test-only")
        source_pair(sdk, root / "source", url, env, server)
        for case in (stale, mixed):
            case(sdk, root / case.__name__ / "local", None, os.environ)
            case(sdk, root / case.__name__ / "http", url, env, server)
