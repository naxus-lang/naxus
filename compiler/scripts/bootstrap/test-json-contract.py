"""One wire corpus, observed through independent public JSON APIs.

The host supplies bytes, never a parsed object. This preserves duplicate keys,
escapes and number spellings through the last reader.
"""
import csv
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures/json-contract"
NATIVE = runpy.run_path(str(HERE / "test-json-list-integers.py"))
BASE = NATIVE["BASE"]
run = BASE["run"]
with (FIX / "text.tsv").open(encoding="utf-8") as f:
    TEXT = list(csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE))
assert len({r["input"] for r in TEXT}) == len(TEXT) >= 17
# raw, expected HTTP output (None for failure), JS record reason, JS output
ARRAYS = [
    ('{"tags":[]}', '{"tags":[]}', "", ["0"]),
    ('{"tags":["","日","日"]}', '{"tags":["","日","日"]}', "", ["3", "", "日", "日"]),
    ('{"tags":["a",false,"b"]}', None, "expected string: tags[1]", []),
    ('{"tags":null}', None, "expected array: tags", []),
    ('{"tags":{}}', None, "expected array: tags", []),
    ('{}', None, "missing tags", []),
    ('{"tags":[],"x":false}', None, "unknown field", []),
    (r'{"tags":[],"ta\u0067s":["b"]}', '{"tags":[]}', "duplicate field", []),
    ('{"tags":["next"]}', '{"tags":["next"]}', "", ["1", "next"]),
]
MAPS = [
    ('{}', "null"), ('{"meta":null}', "null"), ('{"meta":{}}', "absent"),
    ('{"meta":{"x":"初"}}', "初"), ('{"meta":{"x":"a","x":"b"}}', "b"),
    ('{"meta":{"x":"a","y":1}}', None), ('{"meta":[]}', None),
    ('{"meta":{"x":{"a":"b"}}}', None), ('{"meta":{"x":""}}', ""),
]
# raw, Native input result, JS strict error. Only the named optional path
# substitutes an empty list for an absent key. Explicit null is still a value.
EMPTY = '{"entry":{"tags":[]}}'
BOXES = [
    (EMPTY, EMPTY, ""), ('{"entry":{}}', EMPTY, "entry.tags"),
    ('{"entry":{"tags":null}}', None, "entry.tags"),
    ('{"entry":{"tags":["first",false]}}', None, "entry.tags[1]"),
    ('{"entry":{"tags":["初"]}}', '{"entry":{"tags":["初"]}}', ""),
]
SCHEMAS = {
    "item": "struct Item { name: string; }",
    "name": "struct Name { name: string; }",
    "labels": "struct Labels { tags: List<string>; }",
    "values": "struct Values { meta?: Map<string, string>; }",
    "box": 'import { Labels } from "./labels.nx";\nstruct Box { entry: Labels; }',
    "update": 'struct Update { name?: string = "unused"; }',
    "change": 'import { Update } from "./update.nx";\nstruct Change { entry: Update; }',
}


def materialize(work, target):
    work.mkdir()
    BASE["project"](work, target)
    for name, source in SCHEMAS.items():
        (work / (name + ".nx")).write_text(source + "\n")
    return work


def text(value):
    return "" if value == "<empty>" else value


def native(work, sdk):
    inputs = ["[" + row["input"] + "]" for row in TEXT]
    expected = [text(row["list"]) for row in TEXT]
    inputs += ['[{"name":"a"},{"name":null},{"name":"b"}]', '[{"name":"again"}]']
    expected += ["!", "again"]
    emit = """let rowsID = Json.decode<List<Item>>(INPUT);
    if (Json.peekDecodeOk()) { console.log(rowsID[0].name); } else { console.log("!"); }"""
    literal = [emit.replace("ID", str(i)).replace("INPUT", "'" + raw + "'")
               for i, raw in enumerate(inputs)]
    dynamic = emit.replace("ID", "").replace("INPUT", "args[i]")
    (work / "main.nx").write_text(NATIVE["PROCESS"] + "\n    ".join(literal) + """
    let args = this.process.args();
    for (let i = 0; i < args.length(); i = i + 1) {
      """ + dynamic + """
    }
    return 0.0;
  }
}
""")
    for profile, opt in NATIVE["PROFILES"]:
        exe, ir = NATIVE["build"](work, sdk, profile, "text")
        assert "call ptr @naxus_json_parse_value" in ir and "@json." in ir
        assert "call ptr @naxus_json_number_token" not in ir
        result = run(work, exe, *inputs)
        assert result.stdout.splitlines() == expected * 2, (profile, result)
        check, env = NATIVE["tracked_program"](work, sdk, ir, opt)
        tracked = run(work, check, *inputs, env=env)
        assert tracked.stdout == result.stdout and tracked.stderr.endswith("remaining=0 live=0\n"), tracked
        print(profile, len(inputs), "Native literal + argv, rollback, ASan OK", flush=True)


@contextmanager
def server(work, sdk, profile, flags):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        (work / "main.nx").write_text(BASE["SERVER"].replace("19273", str(port)))
        run(work, sdk / "bin/naxus", "build", *flags)
    proc = subprocess.Popen([work / "out" / profile / "probe"], cwd=work)
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        for _ in range(300):
            assert proc.poll() is None
            try:
                conn.connect()
                break
            except ConnectionRefusedError:
                time.sleep(.01)

        def post(route, raw, status, expected):
            conn.request("POST", "/json/" + route, raw.encode(), {"Content-Type": "application/json"})
            response = conn.getresponse()
            actual = response.status, response.read().decode()
            assert actual == (status, expected), (profile, route, raw, actual, status, expected)
            return actual[1]

        yield post
    finally:
        conn.close()
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)


def joint(work, sdk):
    api = materialize(work / "api", "native")
    js = materialize(work / "js", "js")
    shutil.copy2(FIX / "demo-controller.nx", api)
    shutil.copy2(FIX / "reader.nx", js / "main.nx")
    # Only the transport is stubbed. Run the SDK's complete generated program,
    # including the normal callback, typed schema, row reader and encoder.
    (js / "host.mjs").write_text("""globalThis.fetch = async () => new Response(process.argv[3]);
await import(process.argv[2]);
""")
    for profile, _ in NATIVE["PROFILES"]:
        flags = ["--release"] if profile == "release" else []
        run(js, sdk / "bin/naxus", "build", *flags)
        module = js / "out" / profile / "main.mjs"
        for helper in ("nxJsonRecord", "nxJsonStrict", "nxJsonEnvelope", "nxHttpRequest"):
            assert module.read_text().count("function " + helper + "(") == 1, helper

        def read(raw):
            result = run(js, "node", "host.mjs", module, raw)
            return result.stdout.splitlines()

        with server(api, sdk, profile, flags) as post:
            for row in TEXT:
                raw = row["input"]
                old, error = row["decode"], row["inputError"]
                if old == "!":
                    post("flat", raw, 400, "$json")
                else:
                    post("flat", raw, 200, '{"name":"' + text(old) + '"}')
                if error == "-":
                    post("input", raw, 200, '{"name":"' + text(row["last"]) + '"}')
                else:
                    post("input", raw, 400, error)
                expected = ["1", row["kind"]]
                if row["kind"] == "string":
                    expected.append(text(row["last"]))
                expected.extend(["", text(old)] if row["strictError"] == "-" else [row["strictError"]])
                result = read(raw)
                assert result[3:-2] == expected, (profile, raw, result, expected)
            for raw, body, reason, values in ARRAYS:
                post("labels", raw, 400 if body is None else 200, "$json" if body is None else body)
                result = read(raw)
                assert result[6:-1] == [reason, *values], (profile, raw, result)
            for raw, value in MAPS:
                post("values", raw, 400 if value is None else 200, "$json" if value is None else value)
            for raw, body, error in BOXES:
                post("box", raw, 400 if body is None else 200, "entry.tags" if body is None else body)
                result = read(raw)
                assert result[7:] == ([error] if error else ["", "0" if raw == EMPTY else "1"]), result
            for raw, state in [('{"entry":{}}', "omit"), ('{"entry":{"name":null}}', "null"),
                               ('{"entry":{"name":""}}', "value")]:
                post("patch", raw, 200, state)
            item, box, patch = read("{}")[:3]
            echoed = post("input", item, 200, r'{"name":"𠮷\"文"}')
            assert read(echoed)[3:8] == ["1", "string", '𠮷"文', "", '𠮷"文']
            nested = post("box", box, 200, '{"entry":{"tags":["初"]}}')
            assert read(nested)[7:] == ["", "1"]
            post("patch", patch, 200, "null")
            print(profile, "HTTP, strict, arrays, maps, row API and round trips OK", flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        native(materialize(root / "native", "native"), sdk)
        joint(root, sdk)
