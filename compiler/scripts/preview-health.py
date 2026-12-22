"""Check a freshly built example server, then stop only the process we started."""
import http.client
import subprocess
import sys
import time

port = int(sys.argv[2]) if len(sys.argv) > 2 else 19084
with subprocess.Popen([sys.argv[1]]) as server:
    try:
        deadline = time.monotonic() + 10
        while True:
            if server.poll() is not None:
                raise SystemExit("Server exited before startup")
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                client.request("GET", "/api/health")
                response = client.getresponse()
                if response.status != 200 or response.read() != b"ok":
                    raise SystemExit("Expected HTTP 200 and body 'ok'")
                print("GET /api/health 200 ok")
                break
            except ConnectionRefusedError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
            finally:
                client.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            raise
    if server.returncode:
        raise SystemExit(f"Unexpected server exit {server.returncode}")
