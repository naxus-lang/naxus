"""Exercise the native pm against a disposable loopback registry, never a user's endpoint."""
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
import child_process
from pathlib import Path
from publication_fixture import approve
from publication_cases import exercise_publication
from release_cases import exercise_releases
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


class Registry(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, code, data=b""):
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        assert not self.headers.get("Authorization")
        self.server.requests.append(self.path)
        data = self.server.data.get(self.path)
        self.respond(404 if data is None else 200, data or b"")

    def do_PUT(self):
        if self.headers.get("Authorization") != "Bearer test-only":
            return self.respond(403)
        _, api, name, key, leaf = self.path.split("/")
        if api != "v1" or name not in ("books", "titles", "catalog", "bridge", "gateway", "wrapper"):
            return self.respond(403)
        data = self.rfile.read(int(self.headers["Content-Length"]))
        store = self.server.data
        if getattr(self.server, "interrupt", None) == self.path:
            self.server.interrupt = None
            return self.respond(503)
        if key == "blobs":
            if sha256(data).hexdigest() != leaf:
                return self.respond(400)
        else:
            if leaf != "files" or self.headers.get("If-None-Match") != "*":
                return self.respond(400)
            if self.path in store:
                return self.respond(412)
            index = f"/v1/{name}/versions"
            store[index] = store.get(index, b"") + key.encode() + b"\n"
        store[self.path] = data
        self.respond(201)


def native(binary, root, server, url, env):
    def call(project, *args, fails=False):
        result = subprocess.run([binary, *args], cwd=project, env=env, capture_output=True,
                                text=True, timeout=30)
        assert result.returncode == int(fails), result
        assert "test-only" not in result.stdout + result.stderr
        return result.stdout

    catalog = root / "catalog"
    shutil.copytree(Path(__file__).parent / "fixtures/native-values/catalog", catalog)
    call(catalog, "build", "--release")
    call(catalog, *approve(catalog, url))
    for package, dep, body in [
        ("bridge", "catalog", """import { Store as Original, Book as Entry } from 'catalog';
@Module({ exports: [Original, Entry] }) class Bridge {}"""),
        ("gateway", "bridge", """import { Book as Row } from 'bridge';
import { Reader } from './reader.nx';
@Module({ exports: [Row, Reader] }) class Gateway {}"""),
        ("wrapper", "gateway", """import { Book, Reader } from 'gateway';
@Module({ exports: [Book, Reader] }) class Wrapper {}""")
    ]:
        folder = root / package
        (folder / "src").mkdir(parents=True)
        (folder / "naxus.toml").write_text(
            f'name="{package}"\nversion="1.0.0"\n[dependencies]\n{dep}="1"\n')
        (folder / "src/main.nx").write_text("import { Module } from '@naxus/app';\n" + body + "\n")
        if package == "gateway":
            (folder / "src/reader.nx").write_text("""import { Book as Item, Store } from 'bridge';
class Reader {
  constructor(private store: Store) {}
  make(name: string): Item { return this.store.make(name); }
  title(book: Item): string { return book.title; }
  list(book: Item): List<Item> { let items = new List<Item> {}; items.add(book); return items; }
}
""")
        call(folder, "install", "--registry", url)
        call(folder, "build")
        call(folder, *approve(folder, url))
    for package in ("catalog", "bridge", "gateway", "wrapper"):
        rows = server.data[f"/v1/{package}/1.0.0/files"].decode().splitlines()
        assert {line.split(" ")[1] for line in rows} == {
            "naxus.toml", package + ".nxi", package + ".nxi.inputs", package + ".nxi.o"}
        shutil.rmtree(root / package)

    client = root / "client"
    (client / "src").mkdir(parents=True)
    (client / "naxus.toml").write_text('name="demo"\nversion="1.0.0"\n[dependencies]\nwrapper="1"\n')
    main = client / "src/main.nx"
    source = """import { Reader, Book as Article } from 'wrapper';
class App {
  constructor(private reader: Reader) {}
  run() {
    let book: Article = this.reader.make("本");
    console.log(this.reader.title(book));
    console.log(this.reader.list(book)[0].count);
    return 0.0;
  }
}
"""
    main.write_text(source)
    fetch = ("install", "--registry", url)
    files = "/v1/gateway/1.0.0/files"
    saved = server.data[files]
    lock = client / "naxus.lock"
    for invalid in (saved + b"- src\n", saved.replace(b"gateway.nxi.o", b"other.nxi.o"),
                    b"\n".join(saved.splitlines()[:-1]) + b"\n"):
        server.data[files] = invalid
        call(client, *fetch, fails=True)
        assert not lock.exists()
    # A valid transport hash for an old indirect package must not bypass
    # the same distribution check used for a local registry and cached pins.
    row, = (line for line in saved.splitlines() if line.endswith(b" gateway.nxi.inputs"))
    key = row.split()[0].decode()
    record = server.data["/v1/gateway/blobs/" + key]
    previous = record.replace(b"interface-v3", b"interface-v1").replace(b"native-v4", b"native-v2")
    previous = previous.replace(b"nxi-3", b"nxi-1")
    assert previous != record
    digest = sha256(previous).hexdigest()
    server.data["/v1/gateway/blobs/" + digest] = previous
    server.data[files] = saved.replace(key.encode(), digest.encode())
    failure = call(client, *fetch, fails=True)
    assert "gateway 1.0.0" in failure and "incompatible distribution format" in failure and "Rebuild" in failure, failure
    assert not lock.exists()
    # A complete file list and valid transport hashes cannot make an
    # unrelated object match the public definition and its build record.
    records = saved.splitlines(keepends=True)
    for line in records:
        if line.endswith(b" gateway.nxi.o\n"):
            wrong = b"mismatched object"
            digest = sha256(wrong).hexdigest()
            server.data["/v1/gateway/blobs/" + digest] = wrong
            server.data[files] = saved.replace(line, digest.encode() + b" gateway.nxi.o\n")
    assert "public definition mismatch" in call(client, *fetch, fails=True)
    assert not lock.exists()
    server.data[files] = saved
    call(client, *fetch)
    before = lock.read_bytes()
    for mode in ([], ["--release"]):
        assert call(client, "run", *mode) == "本\n42\n"
    depot = client / ".naxus/packages"
    assert not list(depot.rglob("*.nx"))
    assert all(not f.stat().st_mode & 0o222 for f in depot.rglob("*.nxi"))
    main.write_text(source.replace("from 'wrapper'", "from 'gateway'"))
    assert "undeclared dependency" in call(client, "check", fails=True)
    main.write_text(source.replace("Reader, Book", "Store, Book"))
    assert "unknown export" in call(client, "check", fails=True)
    main.write_text(source)
    server.data[files] = saved + b"- src\n"
    call(client, "update", "--registry", url, fails=True)
    assert lock.read_bytes() == before
    server.data[files] = saved
    shutil.rmtree(depot)
    call(client, *fetch)
    assert lock.read_bytes() == before
    call(client, "install")
    assert call(client, "run") == "本\n42\n"
    print("source-free native registry, re-exports, external records and pinned restore passed")


def exercise(binary, root, server):
    url = f"http://127.0.0.1:{server.server_port}"
    env = dict(os.environ, NAXUS_REGISTRY_URL=url, NAXUS_REGISTRY_TOKEN="test-only")
    app = root / "shop"
    app.mkdir(parents=True)
    (root / "naxus.workspace.toml").write_text('[packages]\nshop="shop"\n')
    (app / "naxus.toml").write_text('name="shop"\nversion="1"\n[dependencies]\nbooks="1"\n')
    lock = root / "naxus.lock"
    packages = root / ".naxus/packages"

    def call(*args, cwd=root, success=True, **settings):
        result = subprocess.run([binary, *args], cwd=cwd, capture_output=True,
                                env={**env, **settings}, timeout=20)
        assert result.returncode == (0 if success else 1), (args, result)
        assert b"test-only" not in result.stdout + result.stderr
        assert not list(root.parent.rglob(".naxus-stage-*"))
        assert not (app / ".naxus").exists()

    install = ("install", "--registry", url)
    for name in ("titles", "books"):
        project = root.parent / name
        (project / "src/nested/empty").mkdir(parents=True)
        (project / "src/nested/data.bin").write_bytes(bytes(range(256)))
        dependency = '[dependencies]\ntitles="1"\n' if name == "books" else ""
        manifest = project / "naxus.toml"
        manifest.write_text(f'name="{name}"\nversion="1.0.0"\n' + dependency)
        (project / "src/nested/empty/.keep").touch()
        if dependency:
            call(*install, cwd=project)
        publish = approve(project, url)
        call(*publish, cwd=project, success=False, NAXUS_REGISTRY_TOKEN="")
        call(*publish, cwd=project, success=False, NAXUS_REGISTRY_TOKEN="bad")
        call(*publish, cwd=project, success=False, NAXUS_REGISTRY_URL=url+"0")
        call(*publish, cwd=project)
        call(*publish, cwd=project, success=False)
    call(*install)
    before = lock.read_bytes()
    assert (packages / "titles/1.0.0/src/nested/data.bin").read_bytes() == bytes(range(256))
    assert (packages / "books/1.0.0/src/nested/empty").is_dir()
    project = root.parent / "titles"
    manifest = project / "naxus.toml"
    manifest.write_text('name="titles"\nversion="1.1.0"\n')
    call(*approve(project, url), cwd=project)
    shutil.rmtree(packages)
    server.requests.clear()
    call(*install, cwd=app)
    assert before == lock.read_bytes()
    assert not any(path.endswith("/versions") for path in server.requests)
    files = "/v1/titles/1.1.0/files"
    blob = "/v1/titles/blobs/" + sha256(bytes(range(256))).hexdigest()
    for key, bad in [("/v1/id", b"other"), (blob, b"modified"), (files, b"- src/../../escape\n"),
                     (files, server.data[files]*2), ("/v1/titles/versions", b"../attack\n")]:
        original = server.data[key]
        server.data[key] = bad
        call("update", "--registry", url, success=False)
        assert before == lock.read_bytes() and not (packages / "titles/1.1.0").exists()
        server.data[key] = original
    call("update", "--registry", url)
    assert b"titles 1.1.0 " in lock.read_bytes()
    native(binary, root.parent / "native", server, url, env)
    server.shutdown()
    call("install")
    print("registry authentication, immutable publish, transitive install, pinned restore, integrity, update and offline reuse passed")


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), Registry) as server, TemporaryDirectory() as folder:
        server.data = {"/v1/id": b"test-registry\n"}
        server.requests = []
        Thread(target=server.serve_forever, daemon=True).start()
        child_process.transfer(Path(sys.argv[1]).resolve(), Path(folder).resolve(), server)
        server.data = {"/v1/id": b"test-registry\n"}
        server.requests.clear()
        exercise_publication(Path(sys.argv[1]).resolve(), server)
        exercise_releases(Path(sys.argv[1]).resolve(), server)
        server.data = {"/v1/id": b"test-registry\n"}
        server.requests.clear()
        exercise(Path(sys.argv[1]).resolve() / "bin/naxus", Path(folder).resolve() / "workspace", server)
