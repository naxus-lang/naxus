"""Exercise the native pm against a disposable loopback registry, never a user's endpoint."""
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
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
        if api != "v1" or name not in ("books", "titles"):
            return self.respond(403)
        data = self.rfile.read(int(self.headers["Content-Length"]))
        store = self.server.data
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


def exercise(binary, root, server):
    url = f"http://127.0.0.1:{server.server_port}"
    env = dict(os.environ, NAXUS_REGISTRY_URL=url, NAXUS_REGISTRY_TOKEN="test-only")
    app = root / "shop"
    app.mkdir(parents=True)
    (root / "naxus.workspace.toml").write_text('[members]\nshop="shop"\n')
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

    publish = ("publish", "--to", url)
    install = ("install", "--registry", url)
    for name in ("books", "titles"):
        project = root.parent / name
        (project / "src/nested/empty").mkdir(parents=True)
        (project / "src/nested/data.bin").write_bytes(bytes(range(256)))
        dependency = '[dependencies]\ntitles="1"\n' if name == "books" else ""
        manifest = project / "naxus.toml"
        manifest.write_text(f'name="{name}"\nversion="1.0.0"\n' + dependency)
        call(*publish, cwd=project, success=False, NAXUS_REGISTRY_TOKEN="")
        call(*publish, cwd=project, success=False, NAXUS_REGISTRY_TOKEN="bad")
        call(*publish, cwd=project, success=False, NAXUS_REGISTRY_URL=url+"0")
        call(*publish, cwd=project)
        call(*publish, cwd=project, success=False)
    call(*install)
    before = lock.read_bytes()
    assert (packages / "titles/1.0.0/src/nested/data.bin").read_bytes() == bytes(range(256))
    assert (packages / "books/1.0.0/src/nested/empty").is_dir()
    manifest.write_text('name="titles"\nversion="1.1.0"\n')
    call(*publish, cwd=project)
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
    server.shutdown()
    call("install")
    print("registry authentication, immutable publish, transitive install, pinned restore, integrity, update and offline reuse passed")


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), Registry) as server, TemporaryDirectory() as folder:
        server.data = {"/v1/id": b"test-registry\n"}
        server.requests = []
        Thread(target=server.serve_forever, daemon=True).start()
        exercise(Path(sys.argv[1]).resolve() / "bin/naxus", Path(folder).resolve() / "workspace", server)
