"""Test HTTP field construction, ownership and rollback in the installed SDK."""
from http.client import HTTPConnection
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

helpers = runpy.run_path(str(Path(__file__).with_name("test-json-record.py")))
ROOT, CLANG, run = (helpers[k] for k in ("ROOT", "CLANG", "run"))
SERVER = """import { ApiApplication } from "@naxus/app";
import { HttpServer } from "@naxus/http";
import { DemoController } from "./demo-controller.nx";
@ApiApplication()
class App {
  constructor(private server: HttpServer) {}
  run() { return this.server.listen(19273); }
}
"""
IMPORTS = """import { Controller, Get, Head, CookieOptions, HttpRequest, HttpResponse } from "@naxus/http";
@Controller("/api")
class DemoController {
"""
OPTIONS = 'new CookieOptions { path: "/api", domain: "example.invalid", maxAge: 90, httpOnly: true, secure: true }'
NEXT = 'return Http.redirect("/next?message=a%2Bb&ok=1");'
GOOD = """
    Http.setCookie("sid", "host", false);
    Http.setCookie("sid", "scoped", options);
    Http.setCookie("sid", "updated", options);
    Http.clearCookie("sid", options);
    """ + NEXT
PLAIN = 'return new HttpResponse { status: 200.0, body: "ok", contentType: "text/plain" };'


def source():
    text = IMPORTS + """
  @Get("/fields")
  fields(req: HttpRequest) {
    let tag = req.headers.get("x-tag");
    if (tag == "one, two, three") { return Http.ok("ordered"); }
    return Http.badRequest("lost");
  }
"""
    for method, body in [("Get", GOOD), ("Head", PLAIN)]:
        text += f'  @{method}("/demo")\n  demo{method}(req: HttpRequest) {{\n    let options = {OPTIONS};\n    {body}\n  }}\n'
    text += '  @Get("/plain")\n  plain(req: HttpRequest) { ' + PLAIN + ' }\n'
    text += '  @Get("/limit")\n  limit(req: HttpRequest) { return Http.redirect("/next", "a", "' + "%" * 680 + '"); }\n'
    text += '  @Get("/empty")\n  bare(req: HttpRequest) { Http.setCookie("x", "1", true); return Http.empty(); }\n'
    text += '  @Get("/text")\n  text(req: HttpRequest) { return Http.ok(""); }\n'
    tests = [f'return Http.redirect("{s}");' for s in
             ("", "relative", "//example.invalid", "https://example.invalid", "/a b", "/a?bad=%z", "/path#frag")]
    tests += ['return Http.redirect("/next?x", "a", "1");',
              'return Http.redirect("/next", "a&b", "1");',
              'return Http.redirect("/next", "a", "' + "%" * 681 + '");',
              'Http.setCookie("x", "bad;value", false); ' + NEXT,
              'Http.setCookie("bad name", "value", true); ' + NEXT,
              'let first = Http.redirect("/one"); ' + NEXT,
              'Http.setCookie("x", "' + "x" * 2048 + '", false);\n']
    tests[-1] = tests[-1] * 4 + NEXT
    tests += ['let empty = Http.empty(); ' + NEXT, 'let first = Http.redirect("/"); return Http.empty();',
              'let first = Http.empty(); return Http.empty();', 'let first = Http.empty(); ' + PLAIN]
    for key, invalid in [('"/api"', '"//outside"'), ('"/api"', '"/api?x"'), ("90", "-1"),
                         ("example.invalid", "bad..host"), ("example.invalid", "abc-"),
                         ("example.invalid", "example.invalid; Path=/")]:
        tests.append("let opts = " + OPTIONS.replace(key, invalid) + '; Http.clearCookie("x", opts); ' + NEXT)
    for i, test in enumerate(tests):
        text += f'  @Get("/bad{i}")\n  bad{i}(req: HttpRequest) {{ Http.setCookie("previous", "a", true); {test} }}\n'
    return text + "}\n", len(tests)


def wire(port, proc, count):
    conn = HTTPConnection("127.0.0.1", port, timeout=5)

    def fetch(method, path, status, body, cookies=(), location=()):
        conn.request(method, "/api/" + path)
        res = conn.getresponse()
        assert res.status == status and res.read() == body, (path, res.status)
        assert res.headers.get_all("Set-Cookie", []) == list(cookies), path
        assert res.headers.get_all("Location", []) == list(location), path
        return res

    try:
        for _ in range(200):
            assert proc.poll() is None
            try:
                fetch("GET", "plain", 200, b"ok")
                break
            except ConnectionRefusedError:
                conn.close()
                time.sleep(.025)
        else:
            raise TimeoutError("HTTP fixture did not start")
        scope = "; Path=/api; Domain=example.invalid; SameSite=Lax; HttpOnly; Secure"
        cookies = ["sid=host; Path=/; SameSite=Lax", "sid=scoped" + scope + "; Max-Age=90",
                   "sid=updated" + scope + "; Max-Age=90",
                   "sid=" + scope + "; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT"]
        res = fetch("GET", "demo", 302, b"", cookies, ["/next?message=a%2Bb&ok=1"])
        assert res.getheader("Content-Length") == "0"
        conn.putrequest("GET", "/api/fields")
        for key, value in (("X-Tag","one"), ("x-tag","two"), ("X-TAG","three")):
            conn.putheader(key, value)
        conn.endheaders()
        fields = conn.getresponse()
        assert fields.status == 200 and fields.read() == b"ordered"
        active = conn.sock
        assert fetch("HEAD", "demo", 200, b"").getheader("Content-Length") == "2"
        assert active is not None and conn.sock is active
        fetch("GET", "limit", 302, b"", location=["/next?a=" + "%25" * 680])
        empty = fetch("GET", "empty", 200, b"", ["x=1; Path=/; SameSite=Lax; HttpOnly"])
        assert empty.getheader("Content-Length") == "0" and empty.getheader("Content-Type") is None
        assert fetch("GET", "text", 200, b"").getheader("Content-Type") == "text/plain"
        assert conn.sock is active
        for i in range(count):
            fetch("GET", "bad" + str(i), 500, b"")
        fetch("GET", "plain", 200, b"ok")
    finally:
        conn.close()


def verify(root, sdk):
    cli = sdk / "bin/naxus"
    helpers["project"](root, "native")
    src, count = source()
    ctl = root / "demo-controller.nx"
    ctl.write_text(src)
    for profile in ("debug", "release"):
        with socket.socket() as bound:
            bound.bind(("127.0.0.1", 0))
            port = bound.getsockname()[1]
            (root / "main.nx").write_text(SERVER.replace("19273", str(port)))
            run(root, cli, "build", *(["--release"] if profile == "release" else []))
        proc = subprocess.Popen([root / "out" / profile / "probe"], cwd=root)
        try:
            wire(port, proc, count)
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)
        print(profile, "empty 200, scoped cookies, 302, HEAD, keep-alive and", count, "rejected batches OK")
    # maxAge is an int. Keep the first value beyond its upper bound
    # as a compile-time rejection and exercise a negative age on the wire.
    for bad in [src.replace("maxAge: 90", "maxAge: 2147483648"),
                src.replace("redirect(\"/next?message=a%2Bb&ok=1\")", "redirect(true)"),
                src.replace('clearCookie("sid", options)', 'clearCookie("sid", false)')]:
        assert bad != src
        ctl.write_text(bad)
        run(root, cli, "check", ok=False)

    # A private struct with a different slot order must never reach the C adapter.
    fields = (sdk / "packages/@naxus/http/cookie-options.nx").read_text()
    local = root / "cookie-options.nx"
    ctl.write_text('import { CookieOptions } from "./cookie-options.nx";\n' + src.replace("Head, CookieOptions,", "Head,"))
    local.write_text(fields)
    run(root, cli, "check")
    local.write_text(fields.replace("path: string;\n  domain: string;", "domain: string;\n  path: string;"))
    run(root, cli, "check", ok=False)
    print("invalid arguments and reordered CookieOptions rejected")


def allocations(root):
    strip = "-Wl,-dead_strip" if sys.platform == "darwin" else "-Wl,--gc-sections"
    for level in ("-O0", "-O2"):
        binary = root / "fields"
        run(ROOT, *CLANG, level, "-fsanitize=address", "-DNX_ALLOC_PROFILE", "-Iruntime",
            "-ffunction-sections", "-fdata-sections", strip, "scripts/track-alloc.c",
            "scripts/bootstrap/response-fields.c", "-o", binary)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        for point in range(4):
            if point:
                env["NX_FAIL_AT"] = str(point)
            result = run(root, binary, env=env)
            assert result.stderr.endswith("remaining=0 live=0\n"), result
        print(level, "field ownership and 3 allocation failures OK")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        workspace = Path(folder).resolve()
        allocations(workspace)
        verify(workspace, Path(sys.argv[1]).resolve())
