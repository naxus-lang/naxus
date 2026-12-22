"""Native driver integration on macOS. Use private source copies, loopback and a new PG cluster."""
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
from runpy import run_path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[2]
CLUSTER = run_path(str(ROOT / "scripts/test-web-pg.py"))["cluster"]
FRAME = run_path(str(ROOT / "scripts/test-web.py"))["frame"]
PORTS = {"http": 19080, "pg-http": 19081, "interceptors": 19082, "routing": 19083,
         "web": 19084, "web-pg": 19085, "cqrs-strict/http": 19083}


def request(port, path, status=200, expected=None, data=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET" if data is None else "POST", path, data, {"Content-Type": "application/json"})
        response = conn.getresponse()
        body = response.read().decode()
        assert response.status == status and (expected is None or expected == body), (
            path, response.status, body[:200])
        return body
    finally:
        conn.close()


def websocket(port, path, opcode, msg):
    with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
        sock.sendall((f"GET {path} HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                      "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                      "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n").encode())
        with sock.makefile("rb") as stream:
            assert b" 101 " in stream.readline()
            while stream.readline() not in (b"", b"\r\n"):
                pass
            sock.sendall(FRAME(128 | opcode, msg))
            assert stream.read(2 + len(msg)) == bytes([128 | opcode, len(msg)]) + msg
            sock.sendall(FRAME(136, b""))


def test(work, env, sql, driver, flags):
    sdk = work / "sdk"
    if "--installed" in flags:
        flags = [f for f in flags if f != "--installed"]
        root = driver.parents[1]
        for folder in ("lib", "runtime", "packages"):
            shutil.copytree(root / folder, sdk / folder)
        assert (sdk / "lib/libnaxus_core.a").is_file()
    else:
        (sdk / "lib").mkdir(parents=True)
        shutil.copyfile(ROOT / "target/backend/libnaxus_llvm.dylib", sdk / "lib/libnaxus_llvm.dylib")
        for folder in ("runtime", "packages"):
            shutil.copytree(ROOT / folder, sdk / folder)
    http = sdk / "runtime/naxus_http.c"
    assert "htonl(INADDR_ANY)" in http.read_text()
    http.write_text(http.read_text().replace("htonl(INADDR_ANY)", "htonl(INADDR_LOOPBACK)"))
    examples = work / "examples"
    for name in {*PORTS, "cqrs-strict", "pg"} - {"cqrs-strict/http"}:
        shutil.copytree(ROOT / "examples" / name, examples / name)
    pg = examples / "pg/pg-settings.nx"
    assert "host=127.0.0.1 port=5432" in pg.read_text()
    pg.write_text(pg.read_text().replace("host=127.0.0.1 port=5432", ""))
    assert "host=" not in pg.read_text()
    sql("CREATE TABLE users(id int, name text); INSERT INTO users VALUES (7, 'Ada');"
        "CREATE TABLE m24(name text, pid int)")
    sql("CREATE DATABASE naxus_cqrs")
    db = ["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", "naxus_cqrs"]
    subprocess.run([*db, "-f", examples / "cqrs-strict/schema.sql"], env=env, check=True,
                   stdout=subprocess.DEVNULL)

    def build(name):
        entry = examples / name / "main.nx"
        dest = work / name.replace("/", "-")
        print("build", name, flush=True)
        subprocess.run([driver, "build", entry, sdk, dest, *flags], cwd=work, check=True, timeout=60)
        return dest / "naxus"

    @contextmanager
    def server(name):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
            entry = examples / name / "main.nx"
            assert str(PORTS[name]) in entry.read_text()
            entry.write_text(entry.read_text().replace(str(PORTS[name]), str(port)))
            binary = build(name)
        proc = subprocess.Popen([binary], cwd=work, env=env)
        try:
            for _ in range(150):
                assert proc.poll() is None, (name, proc.returncode)
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except ConnectionRefusedError:
                    time.sleep(.02)
            else:
                raise AssertionError(name)
            yield port
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=4)

    # Never discard an unsupported statement or silently choose a duplicate route.
    for source, before, after in (
        ("main.nx", "Http.serve(", 'console.log("start"); Http.serve('),
        ("user-controller.nx", '@Get("/echo-q")', '@Get("/echo")'),
        ("user-controller.nx", "status: 200.0", 'status: "bad"'),
    ):
        file = examples / "http" / source
        original = file.read_text()
        assert before in original
        file.write_text(original.replace(before, after))
        output = work / "invalid.ll"
        bad = subprocess.run([driver, "compile", examples / "http/main.nx", sdk / "packages", output],
                             cwd=work, capture_output=True, timeout=15)
        assert bad.returncode == 1 and not output.exists(), (source, bad.stdout, bad.stderr)
        file.write_text(original)

    with server("http") as p:
        for path, expected in (("/", "hello"), ("/health", "ok"), ("/api/users/42", "user=42"),
                               ("/api/echo?a=b", "a=b"), ("/api/echo-q?q=hello", "hello")):
            request(p, path, 200, expected)
        request(p, "/unknown", 404)
        request(p, "/api/users", 200, "id=7,null", '{"id":7}')
        request(p, "/api/users", 200, "id=10,tags", '{"id":10,"tags":["a","b"]}')
        request(p, "/api/users", 200, "id=8,collections", '{"id":8,"tags":[],"meta":{"a":"b"}}')
        request(p, "/api/users", 400, "bad json", '{"id":7,"extra":true}')
    with server("routing") as p:
        request(p, "/summary", 200, "summary")
        request(p, "/list", 200, "reports")
        request(p, "/export", 200, "reports")
        request(p, "/other", 410, "report retired")
    with server("interceptors") as p:
        request(p, "/users/list", 200, "alice")
        request(p, "/users/detail", 404, "user not found")
    with server("web") as p:
        request(p, "/api/health", 200, "ok")
        request(p, "/api/wait", 200, "ok")
        for text in ("abc", "def"):
            request(p, "/api/echo", 200, text, text)
        assert request(p, "/feed/events").count("tick") == 10
        updates = request(p, "/feed/updates")
        assert "connected" in updates and updates.index("one") < updates.index("two")
        websocket(p, "/feed/echo", 1, b"test")
        websocket(p, "/feed/binary", 2, bytes(range(32)))
    with server("web-pg") as p:
        request(p, "/db/probe", 200, "ok")
        request(p, "/db/session", 200, "ok")
        assert json.loads(request(p, "/db/rows")) == [{"id": 42}]
        request(p, "/db/pair", 200, "ok", "commit")
        request(p, "/db/pair", 500, data="reject")
        assert sql("SELECT name, count(*), count(distinct pid) FROM m24 GROUP BY name") == "commit|2|1"
    with server("pg-http") as p:
        request(p, "/api/db", 200, "ok")

    def execute(name):
        return subprocess.check_output([build(name)], cwd=work, env=env, timeout=10, text=True)
    assert execute("pg") == "7\nAda\n"
    assert execute("cqrs-strict") == (examples / "cqrs-strict/expected.stdout").read_text()
    lines = execute("cqrs-strict/export")
    assert lines == (work / "articles.jsonl").read_text()
    assert len([json.loads(line) for line in lines.splitlines()]) == 2
    with server("cqrs-strict/http") as p:
        request(p, "/articles/status", 200, "published")
        request(p, "/articles/pair", 409, "rejected", "reject")
        articles = json.loads(request(p, "/articles"))
        assert len(articles) == 2
        slug = articles[0]["slug"]
        assert json.loads(request(p, "/articles/" + slug)) == articles[0]
        request(p, "/articles/pair", 201, "created", "commit")
        assert len(json.loads(request(p, "/articles"))) == 4
        request(p, "/articles/missing", 404, "missing")
        request(p, "/articles", 400, "invalid", "{}")
        payload = dict(slug="sample", title="reader's copy", description="first", body="abc")
        created = json.loads(request(p, "/articles", 201, data=json.dumps(payload)))
        assert all(created[key] == value for key, value in payload.items())
        payload.update(title="updated", version=created["version"])
        updated = json.loads(request(p, "/articles/update", data=json.dumps(payload)))
        assert updated["version"] == created["version"] + 1 and updated["title"] == "updated"
        request(p, "/articles/update", 409, "rejected", json.dumps(payload))
        assert json.loads(request(p, "/articles/sample")) == updated
        # New reader connections must reject write privileges, even on a read-only query.
        subprocess.run([*db, "-c", "GRANT UPDATE ON articles TO naxus_reader"], env=env,
                       check=True, stdout=subprocess.DEVNULL)
        request(p, "/articles/status", 500)
    print("10 applications passed with loopback and a private PostgreSQL cluster")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, CLUSTER() as (env, sql):
        test(Path(tmp).resolve(), env, sql, Path(sys.argv[1]).resolve(), sys.argv[2:])
