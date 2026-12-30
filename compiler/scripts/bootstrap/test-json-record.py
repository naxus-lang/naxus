"""Check two independent List<string> fields without application-specific names."""
from http.client import HTTPConnection
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[2]
CLANG = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]
FIELDS = "struct Labels { first: List<string>; second: List<string>; }"
JS = """import { Labels } from "./labels.nx";
class App {
  run() {
    let old = Json.decode<Labels>('{"second":["old"],"first":[]}');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    let next = Json.decode<Labels>('{"first":["a","a"],"second":["new"]}');
    if (Json.peekDecodeError() != "") { return 1.0; }
    next.first.add("b");
    console.log(old.first.length());
    console.log(old.second[0]);
    console.log(next.first.length());
    console.log(next.second[0]);
    let bad = Json.decode<Labels>('{"first":[],"second":["x",false]}');
    console.log(Json.peekDecodeError());
    let missing = Json.decode<Labels>('{"second":[]}');
    if (Json.peekDecodeOk()) { return 1.0; }
    console.log(next.first[2]);
    return 0.0;
  }
}
"""
SERVER = """import { ApiApplication } from "@naxus/app";
import { HttpServer } from "@naxus/http";
import { DemoController } from "./demo-controller.nx";
@ApiApplication()
class App {
  constructor(private server: HttpServer) {}
  run() { return this.server.listen(19273); }
}
"""
CONTROLLER = """import { Controller, Get, HttpResponse } from "@naxus/http";
import { Labels } from "./labels.nx";
@Controller("/api")
class DemoController {
  @Get("/demo")
  list() {
    let data = new Labels { second: new List<string> {}, first: new List<string> {} };
    data.second.add("abc");
    return new HttpResponse { status: 200.0, body: Json.encode(data), contentType: "application/json" };
  }
}
"""


def run(cwd, *args, ok=True, env=None):
    # The comparison CLI must use its own compiler even in an SDK shell.
    if env is None and "NAXUS_SDK" in os.environ:
        env = os.environ.copy()
        del env["NAXUS_SDK"]
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=60, env=env)
    assert p.returncode == (0 if ok else 1), p
    return p


def project(root, target):
    directive = '' if target == "native" else f'target="{target}"\n'
    (root / "naxus.toml").write_text('name="probe"\nversion="1"\ntype="application"\n'
                                    'entry="main.nx"\n' + directive)


def verify(root, sdk):
    cli = sdk / "bin/naxus"
    project(root, "js")
    fields = root / "labels.nx"
    fields.write_text(FIELDS)
    entry = root / "main.nx"
    entry.write_text(JS)
    run(root, cli, "check")
    for mode in ("debug", "release"):
        run(root, cli, "build", *(["--release"] if mode == "release" else []))
        script = root / "out" / mode / "main.mjs"
        assert script.read_text().count("function nxJsonRecord(") == 1
        p = run(root, "node", script)
        assert p.stdout.splitlines() == ["0", "old", "3", "new", "expected string: second[1]", "b"], p
    fields.write_text(FIELDS.replace("first: List<string>", 'first: List<string> = new List<string> { "a", "初" }'))
    entry.write_text("""import { Labels } from "./labels.nx";
class App {
  run() {
    let a = Json.decode<Labels>('{"second":[]}');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    a.first.add("private");
    let b = Json.decode<Labels>('{"second":[]}');
    console.log(b.first.length(), b.first[1]);
    let c = Json.decode<Labels>('{"first":[],"second":[]}');
    console.log(c.first.length());
    let d = Json.decode<Labels>('{"first":null,"second":[]}');
    console.log(Json.peekDecodeError());
    let e = Json.decode<Labels>('{"extra":[],"second":[]}');
    console.log(Json.peekDecodeError());
    let f = Json.decode<Labels>('{"second":[],"second":[]}');
    console.log(Json.peekDecodeError());
    return 0.0;
  }
}
""")
    for mode in ("debug", "release"):
        run(root, cli, "build", *(["--release"] if mode == "release" else []))
        result = run(root, "node", root / "out" / mode / "main.mjs")
        assert result.stdout.splitlines() == [
            "2", "初", "0", "expected array: first", "unknown field", "duplicate field"], result
    entry.write_text(JS)
    fields.write_text(FIELDS.replace("first: List<string>", "first: string"))
    failed = run(root, cli, "check", ok=False)
    assert "expected required string list fields" in failed.stdout + failed.stderr, failed
    fields.write_text(FIELDS)
    project(root, "native")
    failed = run(root, cli, "check", ok=False)
    assert "record JSON decode requires JS" in failed.stdout + failed.stderr, failed
    entry.write_text(SERVER)
    controller = root / "demo-controller.nx"
    controller.write_text(CONTROLLER)
    run(root, cli, "check")
    ir = root / "server.ll"
    run(root, sdk / "bin/naxus-compiler", "compile", entry, sdk / "packages", ir)
    run(root, "llvm-as", ir, "-o", os.devnull)
    assert "@nx_app_push_text" in ir.read_text()
    for invalid in [
        CONTROLLER.replace('add("abc")', 'add(1)'),
        CONTROLLER.replace("let data =", "let names = new List<string> {}; let data =")
                  .replace("first: new List<string> {}", "first: names"),
        CONTROLLER.replace("first:", "second:"),
        CONTROLLER.replace("List<string>", "List<string, string>"),
    ]:
        controller.write_text(invalid)
        run(root, cli, "check", ok=False)
    print("JS records, independent lists, diagnostics, Native service IR and refusal cases OK", flush=True)


def flat(root, sdk):
    cli = sdk / "bin/naxus"
    project(root, "js")
    row = root / "entry.nx"
    app = root / "main.nx"
    fields = "struct Entry { second: string; first: string; }"
    row.write_text(fields)
    source = """import { Entry } from "./entry.nx";
class App {
  run() {
    let row = new Entry { first: 'a"b', second: "日本語" };
    let body = Json.encodeFields<Entry>(row);
    console.log(body);
    return 0.0;
  }
}
"""
    app.write_text(source)
    for profile in ("debug", "release"):
        run(root, cli, "build", *(["--release"] if profile == "release" else []))
        result = run(root, "node", root / "out" / profile / "main.mjs")
        assert result.stdout.strip() == r'{"second":"日本語","first":"a\"b"}', result
    app.write_text(source.replace("Fields<Entry>(row)", "Fields<Entry>(row.first)"))
    run(root, cli, "check", ok=False)
    app.write_text(source.replace('second: "日本語"', 'second: 1'))
    row.write_text(fields.replace("second: string", "second: int"))
    run(root, cli, "check", ok=False)
    app.write_text(source)
    row.write_text(fields.replace(" }", " extra?: string; }"))
    run(root, cli, "check", ok=False)
    project(root, "native")
    row.write_text(fields)
    app.write_text(SERVER)
    controller = root / "demo-controller.nx"
    endpoint = """import { Controller, Post, HttpRequest } from "@naxus/http";
import { Entry } from "./entry.nx";
@Controller("/test")
class DemoController {
  @Post("/create")
  input(req: HttpRequest) {
    let row = Json.decodeInput<Entry>(req.body, "");
    if (Json.peekDecodeOk() == false) { return Http.empty(); }
    return Http.ok(row.second + row.first);
  }
}
"""
    controller.write_text(endpoint)
    run(root, cli, "check")
    for bad in [endpoint.replace('body, ""', 'body, "first"'), endpoint.replace("Http.empty()", 'Http.empty("text")')]:
        controller.write_text(bad)
        run(root, cli, "check", ok=False)
    controller.write_text(endpoint)
    row.write_text(fields.replace("second: string", "second: int"))
    run(root, cli, "check", ok=False)
    print("Flat requests, typed arguments, field order, quoting and unsupported shapes OK")


def envelope(root, sdk):
    # Neither the field names nor declaration order are specific to articles.
    cli = sdk / "bin/naxus"
    entry = root / "main.nx"
    wrapper = root / "box.nx"
    wrapper.write_text('import { Payload } from "./payload.nx";\nstruct Box { entry: Payload; }')
    (root / "payload.nx").write_text('struct Payload { labels: List<string>; text: string; }')
    project(root, "js")
    source = """import { Box } from "./box.nx";
import { Payload } from "./payload.nx";
class App {
  run() {
    let row = new Payload { text: "日本語", labels: new List<string> {} };
    row.labels.add("A");
    let raw = Json.encodeEnvelope<Box>(row);
    row.labels.add("B");
    console.log(raw);
    return 0.0;
  }
}
"""
    entry.write_text(source)
    for profile in ("debug", "release"):
        run(root, cli, "build", *(["--release"] if profile == "release" else []))
        script = root / "out" / profile / "main.mjs"
        assert "nxHttpWrite" not in script.read_text()
        assert run(root, "node", script).stdout.strip() == '{"entry":{"labels":["A"],"text":"日本語"}}'
    entry.write_text(source.replace("<Box>(row)", "<Box>(row.text)"))
    run(root, cli, "check", ok=False)
    entry.write_text(source)
    project(root, "native")
    run(root, cli, "check", ok=False)
    entry.write_text(SERVER)
    controller = root / "demo-controller.nx"
    read = """import { Controller, Post, HttpRequest } from "@naxus/http";
import { Box } from "./box.nx";
@Controller("/api")
class DemoController {
  @Post("/demo")
  input(req: HttpRequest) {
    let data = Json.decodeInput<Box>(req.body, "entry.labels");
    if (Json.peekDecodeOk() == false) { return Http.badRequest("invalid"); }
    return Http.ok(data.entry.text);
  }
}
"""
    controller.write_text(read)
    ir = root / "input.ll"
    run(root, sdk / "bin/naxus-compiler", "compile", entry, sdk / "packages", ir)
    run(root, "llvm-as", ir, "-o", os.devnull)
    assert "@nx_app_decode_input" in ir.read_text()
    for invalid in ('"entry.text"', '"labels"', '"other.labels"', 'req.path'):
        controller.write_text(read.replace('"entry.labels"', invalid))
        run(root, cli, "check", ok=False)
    print("JS envelope declaration order, ownership, Native input schema and invalid defaults OK", flush=True)


def patch(root, sdk):
    cli = sdk / "bin/naxus"
    entry = root / "main.nx"
    project(root, "js")
    fields = root / "payload.nx"
    fields.write_text("struct Payload { a?: string; b?: string; c?: string; }")
    row = root / "values.nx"
    row.write_text("struct Values { c: string; a: string; b: string; }")
    source = """import { Box } from "./box.nx";
import { Values } from "./values.nx";
class App {
  run() {
    let v = new Values { a: "ignored", b: "ignored", c: "" };
    let m = new Values { b: "null", a: "omit", c: "value" };
    console.log(Json.encodePatch<Box>(v, m));
    return 0.0;
  }
}
"""
    entry.write_text(source)
    for profile in ("debug", "release"):
        run(root, cli, "build", *(["--release"] if profile == "release" else []))
        assert run(root, "node", root / "out" / profile / "main.mjs").stdout.strip() == '{"entry":{"c":"","b":null}}'
    for args in ("v", "v, m, m", "v, m.c", "v.a, m.c"):
        entry.write_text(source.replace("(v, m)", "(" + args + ")"))
        run(root, cli, "check", ok=False)
    entry.write_text(source)
    optional = fields.read_text()
    for wrong in ("a: string;", "x?: string;", "a?: string; d?: string;"):
        fields.write_text(optional.replace("a?: string;", wrong))
        run(root, cli, "check", ok=False)
    fields.write_text(optional)
    project(root, "native")
    run(root, cli, "check", ok=False)
    entry.write_text(SERVER)
    controller = root / "demo-controller.nx"
    update = """import { Controller, Put, Delete, HttpRequest } from "@naxus/http";
import { Box } from "./box.nx";
@Controller("/api")
class DemoController {
  @Put("/users/:name/keys/:id")
  write(req: HttpRequest) {
    if (Json.isObjectOrArray(req.body) == false) { return Http.badRequest("invalid"); }
    let data = Json.decodePatch<Box>(req.body);
    if (Json.peekDecodeOk() == false) { return Http.badRequest("invalid"); }
    if (Json.inputState(data.entry, "b") == "value") { return Http.ok(data.entry.b); }
    return Http.ok(Http.param("name"));
  }
  @Delete("/keys/:id")
  remove(req: HttpRequest) { return Http.ok(Http.param("id")); }
}
"""
    controller.write_text(update)
    ir = root / "patch.ll"
    run(root, sdk / "bin/naxus-compiler", "compile", entry, sdk / "packages", ir)
    run(root, "llvm-as", ir, "-o", os.devnull)
    assert all(name in ir.read_text() for name in ("@nx_app_path_param", "@nx_app_input_state", "@nx_app_json_container"))
    for wrong in [update.replace("isObjectOrArray(req.body)", "isObjectOrArray(1)"),
                  update.replace("isObjectOrArray(req.body)", "isObjectOrArray()"),
                  update.replace("isObjectOrArray(req.body)", "isObjectOrArray<Box>(req.body)"),
                  update.replace('entry, "b"', 'entry, "unknown"'), update.replace('entry, "b"', 'entry, req.body'),
                  update.replace('param("id")', 'param(1)'), update.replace("decodePatch<Box>(req.body)", 'decodeInput<Box>(req.body, "")')]:
        controller.write_text(wrong)
        run(root, cli, "check", ok=False)
    controller.write_text(update)
    fields.write_text(optional.replace("a?: string;", "a: string;"))
    run(root, cli, "check", ok=False)
    print("JS partial text values and modes, Native named parameters, patch IR and refusal cases OK", flush=True)


def input_defaults(root, sdk):
    project(root, "native")
    cli = sdk / "bin/naxus"
    row = root / "entry.nx"
    fields = 'struct Entry { @Required() label: string = "unused"; text: string = "default"; }'
    row.write_text(fields)
    (root / "payload.nx").write_text('struct Payload { @Required() first?: string; second?: string = "unused"; }')
    (root / "box.nx").write_text('import { Payload } from "./payload.nx";\nstruct Box { entry: Payload; }')
    (root / "demo-controller.nx").write_text("""import { Controller, Post, HttpRequest } from "@naxus/http";
import { Entry } from "./entry.nx";
import { Box } from "./box.nx";
@Controller("/test")
class DemoController {
  @Post("/create")
  create(req: HttpRequest) {
    let row = Json.decodeInput<Entry>(req.body, "");
    if (Json.peekDecodeOk() == false) { return Http.badRequest(Json.peekDecodeError()); }
    return Http.ok(row.label + row.text);
  }
  @Post("/patch")
  update(req: HttpRequest) {
    let box = Json.decodePatch<Box>(req.body);
    if (Json.peekDecodeOk() == false) { return Http.badRequest(Json.peekDecodeError()); }
    return Http.ok(Json.inputState(box.entry, "first") + Json.inputState(box.entry, "second"));
  }
}
""")
    cases = [
        ("create", '{}', 400, "label"),
        ("create", '{"label":null}', 400, "label"),
        ("create", '{"label":""}', 200, "default"),
        ("create", '{"label":"x","text":""}', 200, "x"),
        ("create", '{"label":"x","text":null}', 400, "text"),
        ("create", '{"label":"x","text":42}', 400, "$type.text"),
        ("create", '{"label":"x","label":"x"}', 400, "$duplicate"),
        ("patch", '{"entry":{}}', 400, "entry.first"),
        ("patch", '{"entry":{"first":null}}', 200, "nullomit"),
        ("patch", '{"entry":{"first":"","second":null}}', 200, "valuenull"),
    ]
    for profile in ("debug", "release"):
        with socket.socket() as bound:
            bound.bind(("127.0.0.1", 0))
            port = bound.getsockname()[1]
            (root / "main.nx").write_text(SERVER.replace("19273", str(port)))
            run(root, cli, "build", *(["--release"] if profile == "release" else []))
        proc = subprocess.Popen([root / "out" / profile / "probe"], cwd=root)
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            for _ in range(200):
                assert proc.poll() is None
                try:
                    conn.connect()
                    break
                except ConnectionRefusedError:
                    time.sleep(0.01)
            for route, data, status, body in cases:
                conn.request("POST", "/test/" + route, data, {"Content-Type": "application/json"})
                response = conn.getresponse()
                actual = response.status, response.read()
                assert actual == (status, body.encode()), (route, data, actual)
        finally:
            conn.close()
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)
        print(profile, len(cases), "HTTP presence, defaults, null and partial updates passed", flush=True)
    for wrong in ("@Require()", "@Required(true)", "@Required", "@Required() @Required()"):
        row.write_text(fields.replace("@Required()", wrong))
        run(root, cli, "check", ok=False)
    row.write_text(fields)
    run(root, cli, "check")


def tracked(root):
    binary = root / "tracked"
    for opt in ("-O0", "-O2"):
        run(ROOT, *CLANG, opt, "-fsanitize=address", "-DNX_ALLOC_PROFILE", "-Iruntime",
            "-include", "scripts/track-alloc.h", "scripts/track-alloc.c",
            "scripts/bootstrap/json-record.c", "runtime/naxus_application.c", "runtime/naxus_application_json.c",
            "runtime/naxus_json.c", "runtime/naxus_rt.c", "runtime/naxus_list.c",
            "runtime/naxus_service_http.c", "runtime/naxus_http.c",
            "runtime/naxus_map.c", "-lm", "-o", binary)
        env = os.environ.copy()
        env.pop("NX_FAIL_AT", None)
        p = run(root, binary, env=env)
        assert p.stderr.endswith("remaining=0 live=0\n"), p
        count = int(re.search(r"allocations=(\d+)", p.stderr)[1])
        assert count > 20
        for point in range(1, count + 1):
            env["NX_FAIL_AT"] = str(point)
            fail = run(root, binary, ok=False, env=env)
            assert fail.stderr.endswith("remaining=0 live=0\n"), (point, fail)
        print(opt, count, "allocation failures rolled back")


def http(root, sdk):
    root.mkdir()
    project(root, "js")
    probe = Path(__file__).with_name("http-client-test.nx")
    (root / "main.nx").write_text(probe.read_text())
    for profile, flags in (("debug", []), ("release", ["--release"])):
        run(root, sdk / "bin/naxus", "build", *flags)
        print(run(ROOT, "node", "scripts/bootstrap/http-record.mjs", sdk / "runtime/js",
                  root / "out" / profile / "main.mjs").stdout, end="")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        sdk = Path(sys.argv[1]).resolve()
        verify(root, sdk)
        flat(root, sdk)
        envelope(root, sdk)
        patch(root, sdk)
        input_defaults(root, sdk)
        http(root / "client", sdk)
        tracked(root)
