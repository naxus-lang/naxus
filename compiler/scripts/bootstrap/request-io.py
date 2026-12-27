"""Exercise the ordinary native path in measure-pg-boundary's isolated cluster."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from shutil import copytree
import socket
import subprocess
from tempfile import TemporaryDirectory


def stalled_connect(work, env, binary, port, eventually):
    # A private endpoint accepts the startup packet but never replies. A
    # blocking connect would also stall the health request on this one worker.
    with TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(Path(directory) / (".s.PGSQL." + env["PGPORT"])))
        listener.listen(2)
        listener.settimeout(3)
        process = subprocess.Popen([binary], env=dict(env, PGHOST=directory, PGSSLMODE="disable"), cwd=work)
        try:
            def health():
                assert process.poll() is None
                conn = HTTPConnection("127.0.0.1", port, timeout=1)
                try:
                    conn.request("GET", "/api/health")
                    return conn.getresponse().read() == b"ok"
                except ConnectionRefusedError:
                    return False
                finally:
                    conn.close()

            eventually(health)
            for body in ("abandon", "expire"):
                conn = HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.request("POST", "/api/save", body)
                    peer, _ = listener.accept()
                    with peer:
                        peer.settimeout(1)
                        assert peer.recv(4096)
                        assert health()
                        if body == "expire":
                            response = conn.getresponse()
                            assert (response.status, response.read()) == (500, b"connect")
                        else:
                            conn.close()
                        assert peer.recv(4096) == b""
                finally:
                    conn.close()
            assert health()
            print("HTTP native: stalled startup, one-worker health, disconnect and acquire deadline OK")
        finally:
            process.terminate()
            process.wait(timeout=5)


def exercise(work, env, sql, binary, port, workers, eventually):
    sessions = " FROM pg_stat_activity WHERE application_name = 'nx_async'"

    def active():
        return int(sql("SELECT count(*)" + sessions))

    def sleeping(count):
        return sql("SELECT count(*)" + sessions + " AND wait_event='PgSleep'") == str(count)

    def start(value):
        conn = HTTPConnection("127.0.0.1", port, timeout=6)
        conn.request("POST", "/api/save", value.encode())
        return conn

    def finish(conn):
        try:
            response = conn.getresponse()
            return response.status, response.read().decode()
        finally:
            conn.close()

    def send(value):
        return finish(start(value))

    def get(path):
        conn = HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("GET", "/api/" + path)
        return finish(conn)

    def queue(state):
        eventually(lambda: get("queue") == (200, state))

    def rows():
        return sql("SELECT note FROM commands ORDER BY note").splitlines()

    def idle(expected=0):
        queue("empty")
        eventually(lambda: sql("SELECT count(*) FILTER (WHERE state='idle'), count(*)" +
                               sessions) == f"{expected}|{expected}")

    process = subprocess.Popen([binary], env=env, cwd=work)
    clients = []
    ok = (200, "committed")
    try:
        def ready():
            assert process.poll() is None
            try:
                return get("health") == (200, "ok")
            except ConnectionRefusedError:
                return False

        eventually(ready)
        hostile = "雪'); DROP TABLE commands; --𠮷"
        assert send(hostile) == ok
        idle(1)
        assert send("other-settings") == (500, "connect")
        assert send("same") == ok
        idle(1)
        assert sql("SELECT count(DISTINCT pid) FROM commands") == "1"
        assert send(hostile) == (500, "failed")  # unique violation
        idle()
        assert sql("SELECT count(*) FROM commands") == "2"
        assert hostile in rows()
        sql("TRUNCATE commands")
        # Wait for the server-side trigger, not for an arbitrary network delay.
        for n in (1, 2):
            clients.append(start(f"hold{n}"))
            eventually(lambda: sleeping(n))
        assert active() == 2
        assert get("health") == (200, "ok")
        assert send("expire") == (503, "busy")
        queue("empty")
        clients.append(start("drop-head"))
        queue("one")
        clients.append(start("first"))
        queue("full")
        assert send("excess") == (503, "busy")
        clients[2].close()
        queue("one")
        clients.append(start("second"))
        queue("full")
        assert active() == 2
        clients[0].close()
        assert finish(clients[3]) == ok
        assert finish(clients[4]) == ok
        clients[1].close()
        idle(1)
        assert rows() == ["first", "second"]
        assert sql("SELECT string_agg(note, ',' ORDER BY id) FROM commands") == "first,second"
        assert sql("SELECT count(DISTINCT pid) FROM commands") == "1"
        assert send("timeout") == (503, "cancelled")
        idle()
        assert rows() == ["first", "second"]
        # The HTTP deadline is shorter than both SQL timeout and trigger.
        assert send("hold-request")[0] == 503
        idle()
        assert rows() == ["first", "second"]
        # A deferred trigger holds the COMMIT reply past the SQL deadline.
        # The caller cannot infer rollback from the missing reply.
        assert send("unknown") == (500, "unknown")
        idle()
        assert rows() == ["first", "second", "unknown"]
        assert send("recovered") == ok
        idle(1)
        assert sql("SELECT count(DISTINCT pid) FROM commands") == "3"
        print(f"HTTP native workers={workers}: same backend, reset, settings isolation and disposal OK")
        print(f"HTTP native workers={workers}: FIFO, admission timeout, overload, disconnect, request deadline, SQL cancellation, lost COMMIT reply, recovery OK")

        # A server-side disconnect must not silently replay the command.
        assert sql("SELECT pg_terminate_backend(pid)" + sessions) == "t"
        eventually(lambda: active() == 0)
        assert send("stale") == (500, "failed")
        idle()
        assert "stale" not in rows()
        assert send("reopen") == ok
        idle(1)
        # More work than available permits over many release/reacquire cycles.
        sql("TRUNCATE commands")
        values = [f"parallel-{n:02}" for n in range(48)]
        with ThreadPoolExecutor(max_workers=4) as executor:
            assert list(executor.map(send, values)) == [ok] * len(values)
        idle(2)
        assert sql("SELECT count(DISTINCT pid) FROM commands") == "2"
        assert rows() == values
        clients.append(start("hold-stop"))
        eventually(lambda: sleeping(1))
        process.terminate()
        assert process.wait(timeout=5) == 0
        eventually(lambda: active() == 0)
        assert rows() == values
        print(f"HTTP native workers={workers}: 48 commits, stop with SQL in flight, no remaining connections OK")
    finally:
        for client in clients:
            client.close()
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)


def verify(work, build, env, sql, replace, eventually):
    root = Path(__file__).resolve().parents[2]
    # The generic permit does not require any database libraries.
    sample = copytree(root/"examples/web", work/"permit-src")
    copytree(root/"scripts/bootstrap/fixtures/pg-boundary/http-permit", sample, dirs_exist_ok=True)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
        replace(sample/"main.nx", "listen(19084)", f"listen({port})")
        binary, (pq, calls, _) = build("permit", sample, 0)
    assert not pq and not calls
    assert "@PQ" not in (work/"permit/main.ll").read_text()
    process = subprocess.Popen([binary], env=env, cwd=work)
    try:
        def get(path):
            conn = HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request("GET", "/api/" + path)
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        def ready():
            assert process.poll() is None
            try:
                return get("probe") == (200, b"ok")
            except ConnectionRefusedError:
                return False

        eventually(ready)
        assert get("trap")[0] == 500
        assert get("probe") == (200, b"ok")
        print("HTTP permit without libpq, invalid wait and release after checked failure OK")
    finally:
        process.terminate()
        process.wait(timeout=5)
    sql("""
    CREATE TABLE commands(id serial, note text NOT NULL UNIQUE, pid int DEFAULT pg_backend_pid());
    CREATE FUNCTION pause_write() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF coalesce(current_setting('nx.owner', true), '') <> '' THEN
          RAISE EXCEPTION 'session leaked';
      END IF;
      PERFORM set_config('nx.owner', NEW.note, false);
      IF NEW.note LIKE 'parallel-%' THEN PERFORM pg_sleep(0.01); END IF;
      IF NEW.note LIKE 'hold%' OR NEW.note='timeout' THEN PERFORM pg_sleep(9); END IF;
      IF NEW.note='unknown' THEN PERFORM pg_sleep(0.6); END IF;
      RETURN NEW;
    END$$;
    CREATE TRIGGER pause_insert AFTER INSERT ON commands
      FOR EACH ROW WHEN (NEW.note <> 'unknown') EXECUTE FUNCTION pause_write();
    CREATE CONSTRAINT TRIGGER pause_commit AFTER INSERT ON commands DEFERRABLE INITIALLY DEFERRED
      FOR EACH ROW WHEN (NEW.note = 'unknown') EXECUTE FUNCTION pause_write();
    """)
    for workers in (1, 4):
        sql("TRUNCATE commands")
        name = f"request-io-{workers}"
        web = copytree(root/"examples/web", work/(name + "-src"))
        copytree(root/"scripts/bootstrap/fixtures/pg-boundary/http-async", web, dirs_exist_ok=True)
        replace(web/"api-controller.nx", "host=/private/naxus-test-socket ", "")
        replace(web/"http-config.nx", "limits(4,", f"limits({workers},")
        replace(web/"http-config.nx", "512, 30000", "512, 3000")
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
            replace(web/"main.nx", "listen(19084)", f"listen({port})")
            binary, (pq, calls, linked) = build(name, web, 1)
        assert pq and set(calls) == {"PQclear", "PQfinish"}
        assert "nxpq_run" not in linked and "nx_app_select" not in linked
        ir = (work/name/"main.ll").read_text()
        for fn in ("nx_web_acquire", "nx_web_release", "nx_web_wait_io", "nx_web_wait_cleanup",
                   "nx_web_take", "nx_web_store", "PQconnectStart", "PQsendQueryParams", "PQcancelFinish", "PQgetResult"):
            assert "@" + fn + "(" in ir, fn
        assert "@PQexec" not in ir and "@PQconnectdb" not in ir
        if workers == 1:
            stalled_connect(work, env, binary, port, eventually)
        exercise(work, env, sql, binary, port, workers, eventually)
