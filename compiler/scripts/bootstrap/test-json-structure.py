"""Rebuild the SDK tables. Check real readers, including one-sided changes."""
import os
from pathlib import Path
import re
import subprocess
import runpy
import shutil
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CONTRACT = runpy.run_path(str(HERE / "test-json-contract.py"))
NATIVE = CONTRACT["NATIVE"]
run = CONTRACT["run"]
TABLES = ("runtime/naxus_json_tables.h", "runtime/js/nxJsonRecordRules.mjs",
          "runtime/js/nxJsonEnvelopeRules.mjs")


def generated(root, sdk):
    entry = root / "main.nx"
    shutil.copyfile(HERE / "json-tables/generate.nx", entry)
    run(root, sdk / "bin/naxus-compiler", "build", entry, sdk, root / "generator")
    data = run(root, root / "generator/naxus").stdout
    header = data.index("// nxJsonRecordRules\n")
    envelope = data.index("// nxJsonEnvelopeRules\n")
    return dict(zip(TABLES, [data[:header], data[header:envelope], data[envelope:]]))


def tables(root, sdk, write=False):
    for name, expected in generated(root, sdk).items():
        if write:
            (ROOT / name).write_text(expected)
            continue
        assert (ROOT / name).read_text() == expected, name
        assert (sdk / name).read_text() == expected, name
    print("Wrote generated data" if write else "Naxus generated data matches source and installed SDK")


# These are the edges from declaration resolution through specialization to
# host storage. Guard the sensitive edges separately from the value corpus:
# one endpoint could otherwise implement the same observations independently.
EDGES = {
    "src/codegen/llvm/json-decoder.nx": (
        "this.syntax.consume(", "this.syntax.quotedEnd(", "this.syntax.tokenEnd(",
        "this.integers.readSigned(", "policy.missing(", "policy.valueKind(",
        "policy.unknown()", "policy.duplicate()", "call ptr @naxus_json_number_token"),
    "src/semantic/body/calls/json-call.nx": ("policy.reader(ty)", "policy.missing(", '"json reader:"'),
    "src/semantic/application/service-ir.nx": (
        "policy.missing(", 'g.completedInput("@naxus/json/JsonInteger")', '"app:decode_checked"'),
    "src/native/linker/native-selection.nx": ('op.startsWith("app:decode")', 'op.startsWith("app:encode")'),
    "src/native/sdk/sdk-inputs.nx": ('this.component(root, "application_json"',),
    "src/semantic/application/request-methods.nx": ("this.objects.jsonReader(",),
    "src/codegen/llvm/application-emitter.nx": ("@json.read", "this.integerAdapter(v)"),
    "runtime/naxus_application_json.c": (
        "reader(&token,", "nx_json_kind[slot]", "NX_EMPTY_LIST &&", "NX_FLAT_UNKNOWN &&",
        "NX_INPUT_DUPLICATE &&", "NX_TYPE_ERROR", "NX_DUPLICATE_ERROR"),
    "runtime/naxus_json.c": (
        "nx_json_token[first]", "nx_json_hex[d]", "nx_json_edges[state", "nx_json_final[state]", "nx_json_escape[ch]", "nx_json_unescape[next]",
        "NX_MAP_LAST ?", "nx_json_space["),
    "src/codegen/js/js-emitter.nx": ("this.json.numberEdges()", "this.json.numberFinal()", "=nxJsonSlots(",
                                    "this.json.alphabet()"),
    "runtime/js/links.txt": ("nxJsonRecord nxJsonRecordRules", "nxJsonEnvelope nxJsonEnvelopeRules"),
    "packages/@naxus/browser/http-fields.nx": ("this.numbers.readSigned(token,", "this.remember(ticket, row, key,"),
    "runtime/js/nxJsonStrict.mjs": ("readInteger(token,", "edges[state", "final[state]", "nxJsonSyntax", "slots.get(key)"),
    "runtime/js/nxJsonRecord.mjs": ("= nxJsonRecordRules",),
    "runtime/js/nxJsonEnvelope.mjs": ("= nxJsonEnvelopeRules",),
}


def check(name, text):
    for needle in EDGES[name]:
        assert needle in text, (name, needle)
    if name.endswith("json-decoder.nx"):
        assert "fptosi" not in text and "strtod" not in text
    if name.endswith("naxus_json.c"):
        collections = text.split("int naxus_json_fill_list_int(", 1)[1].split("int naxus_json_fill_map_string(", 1)[0]
        assert collections.count("naxus_json_exact_int(") == 2 and "strtod" not in collections
    if name.endswith("nxJsonStrict.mjs"):
        assert all(expr not in text for expr in ("parseInt(", "Number(token)", "BigInt(token)", ".findIndex("))
    if name.endswith("naxus_application_json.c"):
        body = text.split("static int decode_fields(", 1)[1].split("Word nx_app_decode(", 1)[0]
        entry = text.split("Word nx_app_decode_checked(", 1)[1].split("}", 1)[0]
        for marker in ("legacy_reader", "exact_int", "nx_decimal", "strtod"):
            assert marker not in body and marker not in entry
    if name.endswith("service-ir.nx"):
        assert 'this.three(out, row, "decode",' not in text


def edges(sdk):
    for name, required in EDGES.items():
        code = (ROOT / name).read_text()
        check(name, code)
        if name.startswith(("runtime/", "packages/")):
            assert code == (sdk / name).read_text(), name
        for needle in required:
            try:
                check(name, code.replace(needle, "BYPASS"))
            except AssertionError:
                continue
            raise AssertionError((name, needle))
    print("reader edges and", sum(map(len, EDGES.values())), "negative changes OK")


def negative(root, sdk):
    # Build the same application twice. Only the installed integer reader is
    # changed, after the compiler itself was built. Folding must stay intact,
    # and the two runtime adapters must both observe the modified reader.
    alt = root / "changed"
    alt.mkdir()
    shutil.copytree(sdk / "bin", alt / "bin")
    for name in ("runtime", "lib"):
        (alt / name).symlink_to(sdk / name, target_is_directory=True)
    shutil.copytree(sdk / "packages", alt / "packages")
    # Change just one API in the library. Regeneration must observe that
    # difference, without changing the JS record or envelope policies.
    policy = alt / "packages/@naxus/json/json-policy.nx"
    current = policy.read_text()
    policy.write_text(current.replace('unknown(): string {',
        'unknown(): string { if (this.api == "flat") { return "ignore"; }'))
    scratch = root / "regenerate"
    scratch.mkdir()
    expected = {name: (sdk / name).read_text() for name in TABLES}
    marker = "#define NX_FLAT_UNKNOWN 1"
    assert expected[TABLES[0]].count(marker) == 1
    expected[TABLES[0]] = expected[TABLES[0]].replace(marker, "#define NX_FLAT_UNKNOWN 0")
    assert generated(scratch, alt) == expected
    policy.write_text(current)
    print("a single flat-key policy change affected only its generated entry")
    number_runs(root, sdk, alt)
    reader = alt / "packages/@naxus/json/json-integer.nx"
    original = reader.read_text()
    assert original.count("if (start < 0)") == 1
    reader.write_text(original.replace("if (start < 0)", "if (start < 1)"))
    work = CONTRACT["materialize"](root / "integer", "native")
    (work / "item.nx").write_text("struct Item { name: string; n: int; }")
    raw = '[{"name":"a","n":7}]'
    (work / "main.nx").write_text(NATIVE["PROCESS"] + """
    let fixed = Json.decode<List<Item>>('""" + raw + """');
    if (Json.peekDecodeOk()) { console.log(fixed[0].n); }
    else { console.log("invalid"); }
""" + NATIVE["RUNTIME"])
    for source, expected in ((sdk, "7"), (alt, "invalid")):
        exe, ir = NATIVE["build"](work, source, "release", source.name)
        assert ir.count("call ptr @naxus_json_number_token") == 1
        assert run(work, exe, raw).stdout.splitlines() == ["7", expected]
    print("one-sided integer change distinguished argv from the folded literal")
    return alt


def number_runs(root, sdk, alt):
    # Suppress the self-transition for zero in the middle of an integer.
    # No other digit, fraction or exponent should be affected. Build from
    # source against this header, with the original integer reader.
    syntax = alt / "packages/@naxus/json/json-syntax.nx"
    original = syntax.read_text()
    assert original.count('"0440057"') == 1
    syntax.write_text(original.replace('"0440057"', '"0040057"'))
    scratch = root / "transition"
    scratch.mkdir()
    header = generated(scratch, alt)[TABLES[0]]
    syntax.write_text(original)
    assert header != (sdk / TABLES[0]).read_text()
    source = root / "source-edge"
    shutil.copytree(sdk / "runtime", source / "runtime")
    (source / TABLES[0]).write_text(header)
    for name in ("bin", "packages"):
        (source / name).symlink_to(sdk / name, target_is_directory=True)
    (source / "lib").mkdir()
    backend = sdk / "lib/libnaxus_llvm.dylib"
    (source / "lib" / backend.name).symlink_to(backend)
    work = CONTRACT["materialize"](root / "run-edges", "native")
    (work / "item.nx").write_text("struct Item { name: string; n: i64; }")
    (work / "main.nx").write_text(NATIVE["PROCESS"] + NATIVE["RUNTIME"])
    inputs = ['[{"name":"x","n":' + token + '}]' for token in
              ("1234567890123456", "1234567891123456", "-12.0000e+0001", "1e+", "0", "1.0e0")]
    for variant, first in ((sdk, "1234567890123456"), (source, "invalid")):
        exe, _ = NATIVE["build"](work, variant, "release", variant.name)
        assert run(work, exe, *inputs).stdout.splitlines() == [
            first, "1234567891123456", "-120", "invalid", "0", "1"]
    print("Native digit runs observe the generated transition table")


def js_negative(root, sdk, changed):
    for label, source, expected in (("normal", sdk, "100"), ("modified", changed, "n")):
        work = CONTRACT["materialize"](root / label, "js")
        (work / "amount.nx").write_text("struct Amount { n: int; }")
        (work / "main.nx").write_text("""import { Amount } from "./amount.nx";
class App {
  run() {
    let first = Json.decodeStrict<Amount>('{"n":true}');
    if (Json.peekDecodeOk()) { console.log("unexpected"); }
    let amount = Json.decodeStrict<Amount>('{"n":1e2}');
    let error = Json.peekDecodeError();
    if (error == "") { console.log(amount.n); }
    else { console.log(error); }
    return 0.0;
  }
}""")
        run(work, source / "bin/naxus", "build", "--release")
        module = work / "out/release/main.mjs"
        assert run(work, "node", module).stdout.splitlines() == [expected]
        if source == sdk:
            emitted = module.read_text()
            assert emitted.count("const nxJsonSyntax=") == 1
            assert emitted.count("=nxJsonSlots(") == 1
            assert emitted.count("=nxJsonStrict(") == 2
            # Replace only the accepting states in a generated artifact.
            broken = emitted.replace('"0001101001"', '"0000000000"')
            assert broken != emitted
            (work / "broken.mjs").write_text(broken)
            assert run(work, "node", "broken.mjs").stdout.strip() == "n"
    print("strict JS observes both SDK and generated grammar changes")


def unused(root, sdk):
    for target in ("native", "js"):
        work = CONTRACT["materialize"](root / target, target)
        (work / "main.nx").write_text('class App { run() { console.log("ok"); return 0.0; } }')
        run(work, sdk / "bin/naxus", "build", "--release")
        folder = work / "out/release"
        if target == "js":
            source = (folder / "main.mjs").read_text()
            assert "nxJson" not in source and '"fraction"' not in source
        else:
            binary = folder / "probe"
            for marker in (b"naxus_json_", b"JsonInteger", b"nx_json_edges", b"nx_app_decode"):
                assert marker not in binary.read_bytes(), marker
    print("JSON-free Release applications OK")


def array_growth(work, exe, env, profile):
    # The first element owns its keys, descendants and number token both
    # before and after the first resize. Fail every allocation in that move.
    first = '{"long-key-1": [9007199254740993, "long-string"], "a": {}, "b": 1}'
    many = ' [ ' + first + ', ["two"], {"more":[1,2,3]}, null, false ] '
    one = '[' + first + ']'
    result = run(work, exe, "--parse", " [ ] ", one, "[1,", many[:-3], many, env=env)
    assert result.stdout.splitlines() == ["ok", "ok", "invalid", "invalid", "ok"]
    assert result.stderr.endswith("remaining=0 live=0\n"), result
    for value in ("[1]", '{"x":1}', '[{"name":"a","n":123}]'):
        small = run(work, exe, "--parse", value, env=env)
        assert small.stdout == "ok\n" and "allocations=1 " in small.stderr, small
        assert small.stderr.endswith("remaining=0 live=0\n"), small
    large = run(work, exe, "--parse", many, env=env)
    count = int(re.search(r"allocations=(\d+)", large.stderr)[1])
    assert count > 1
    for i in range(1, count + 1):
        result = run(work, exe, "--parse", many, one, env=dict(env, NX_FAIL_AT=str(i)))
        assert result.stdout.splitlines() == ["invalid", "ok"], (i, result)
        assert result.stderr.endswith("remaining=0 live=0\n"), (i, result)
    print(profile, count, "array growth failures released, next input OK")


def tracked(work, sdk, code):
    # Keep the real emitted reader, its result drop and all dependencies.
    # Replace the network entry only so we can force failure at each allocation.
    core, boundary, _ = code.partition("define i64 @nx_application_body(")
    assert boundary and core.count("define internal i32 @json.read(") == 1
    module = work / "tracked.ll"
    module.write_text(core.replace("define internal i32 @json.read(", "define i32 @tested_reader("))
    NATIVE["instrument"](module)
    runtime = sdk / "runtime"
    env = os.environ.copy()
    env.pop("NX_FAIL_AT", None)
    valid = '{"tags":["a","b"],"n":-5.00E1}'
    inputs = ['{"tags":["a","b"],"n":1.00000000000000001}', valid,
              '{"tags":["a",123]}', '{"tags":[]}', '{"tags":[],"n":null}', valid]
    for profile, opt in NATIVE["PROFILES"]:
        exe = work / ("request-" + profile)
        run(ROOT, *CONTRACT["BASE"]["CLANG"], "-Wno-override-module", opt, "-fsanitize=address",
            "-DNX_ALLOC_PROFILE", "-I", runtime, "-include", "scripts/track-alloc.h",
            "scripts/track-alloc.c", module, HERE / "json-tables/request.c",
            *(runtime / f"naxus_{unit}.c" for unit in ("application", "application_json", "json", "rt", "list", "map", "process")),
            "-lm", "-o", exe)
        result = run(work, exe, *inputs, env=env)
        assert result.stdout.splitlines() == ["invalid", "-50", "invalid", "70", "invalid", "-50"]
        assert result.stderr.endswith("remaining=0 live=0\n"), result
        single = run(work, exe, valid, env=env)
        count = int(re.search(r"allocations=(\d+)", single.stderr)[1])
        assert count > 0
        for i in range(1, count + 1):
            attempt = subprocess.run([exe, valid], cwd=work, text=True, capture_output=True, timeout=5,
                                     env=dict(env, NX_FAIL_AT=str(i)))
            assert attempt.returncode in (0, 1), (i, attempt)
            assert attempt.stdout in ("", "invalid\n"), (i, attempt)
            assert attempt.stderr.endswith("remaining=0 live=0\n"), (i, attempt)
        print(profile, count, "request failures released, next input OK")
        array_growth(work, exe, env, profile)
        inputs_old, expected = [], []
        for row in NATIVE["CASES"]:
            raw, value = row["token"], row["i64"]
            inputs_old.extend(("[1," + raw + "]", '{"n":1,"n":' + raw + "}"))
            expected.extend(["invalid" if value in ("syntax", "range", "fraction") else value] * 2)
        result = run(work, exe, "--collections", *inputs_old, env=env)
        assert result.stdout.splitlines() == expected
        assert result.stderr.endswith("remaining=0 live=0\n"), result
        print(profile, "compatibility list and map use exact signed 64-bit tokens")


def plans(work, sdk):
    # Exercise both installed and source-only SDKs. Assembly names alone
    # cannot prove the link plan excluded the adapter from an HTTP-only app.
    source = work / "source"
    source.mkdir()
    for name in ("runtime", "packages"):
        (source / name).symlink_to(sdk / name, target_is_directory=True)
    (source / "lib").mkdir()
    backend = sdk / "lib/libnaxus_llvm.dylib"
    (source / "lib" / backend.name).symlink_to(backend)
    controller = work / "demo-controller.nx"
    env = dict(os.environ, NAXUS_BOOTSTRAP_TRACE="1")
    for profile, _ in NATIVE["PROFILES"]:
        flags = ["--release"] if profile == "release" else []
        suffix = "" if flags else "_debug"
        for mode, package in (("archive", sdk), ("sources", source), ("unused", sdk)):
            original = controller.read_text()
            if mode == "unused":
                controller.write_text("""import { Controller, Post, HttpRequest } from "@naxus/http";
@Controller("/json")
class DemoController {
  @Post("/ping")
  ping(req: HttpRequest) { return Http.ok("ok"); }
}
""")
            dest = work / (mode + profile)
            try:
                result = run(work, sdk / "bin/naxus-compiler", "build", work / "main.nx",
                             package, dest, *flags, env=env)
            finally:
                controller.write_text(original)
            link, = (line for line in result.stderr.splitlines() if line.startswith("link\t"))
            selected = [Path(entry).name for entry in link.split("\t") if "naxus_application_json" in entry]
            if mode == "unused":
                assert not selected, selected
                if flags:
                    product = (dest / "naxus").read_bytes()
                    assert b"nx_app_decode" not in product and b"naxus_json_parse" not in product
            else:
                expected = f"libnaxus_application_json{suffix}.a" if mode == "archive" else "naxus_application_json.c"
                assert selected == [expected], selected
                if flags:
                    product = (dest / "naxus").read_bytes()
                    assert b"nx_app_decode_checked" in product and b"naxus_json_legacy_reader" not in product
        print(profile, "exactly one JSON request adapter, none for plain HTTP")


def application(root, sdk, changed):
    work = CONTRACT["materialize"](root / "app", "native")
    # The named schemas and order differ. Both calls must use one reader,
    # including when a required field has a declared default.
    (work / "amount.nx").write_text("struct Amount { n: int; }")
    (work / "wide.nx").write_text("struct Wide { n: i64 = -9007199254740993; }")
    (work / "entry.nx").write_text('struct Entry { @Required() id: string = "ignore"; label: string = "initial"; }')
    (work / "settings.nx").write_text("""struct Settings {
  @Required() id: string = "unused";
  label?: string = "初";
  n: int = -2;
  enabled: boolean = true;
  ratio: double = 1.25;
  tags: List<string> = new List<string> {};
}""")
    (work / "group.nx").write_text('import { Amount } from "./amount.nx";\nstruct Group { items: List<Amount>; total: int; }')
    controller = work / "demo-controller.nx"
    controller.write_text("""import { Controller, Post, HttpRequest } from "@naxus/http";
import { Group } from "./group.nx";
import { Amount } from "./amount.nx";
import { Settings } from "./settings.nx";
import { Wide } from "./wide.nx";
import { Entry } from "./entry.nx";
@Controller("/json")
class DemoController {
  @Post("/declared")
  declared(req: HttpRequest) {
    let row = Json.decode<Entry>(req.body);
    if (Json.peekDecodeOk() == false) { return Http.badRequest(Json.peekDecodeError()); }
    return Http.ok(Json.encode(row));
  }
  @Post("/request")
  request(req: HttpRequest) {
    let row = Json.decodeInput<Entry>(req.body, "");
    if (Json.peekDecodeOk() == false) { return Http.badRequest(Json.peekDecodeError()); }
    return Http.ok(Json.encode(row));
  }
  @Post("/group")
  group(req: HttpRequest) {
    let data = Json.decode<Group>(req.body);
    if (Json.peekDecodeOk() == false) { return Http.badRequest(Json.peekDecodeError()); }
    return Http.ok(Json.encode(data));
  }
  @Post("/integer")
  integer(req: HttpRequest) {
    let amount = Json.decode<Amount>(req.body);
    if (Json.peekDecodeOk() == false) { return Http.badRequest(Json.peekDecodeError()); }
    return Http.ok(Json.encode(amount));
  }
  @Post("/wide")
  wide(req: HttpRequest) {
    let amount = Json.decode<Wide>(req.body);
    if (Json.peekDecodeOk() == false) { return Http.badRequest(Json.peekDecodeError()); }
    return Http.ok(Json.encode(amount));
  }
  @Post("/wide-list")
  wideList(req: HttpRequest) {
    let amount = Json.decode<Wide>(req.body);
    if (Json.peekDecodeOk() == false) { return Http.badRequest(Json.peekDecodeError()); }
    let rows = new List<Wide> {};
    rows.add(amount);
    return Http.ok(Json.encode(rows));
  }
  @Post("/settings")
  settings(req: HttpRequest) {
    let data = Json.decode<Settings>(req.body);
    if (Json.peekDecodeOk() == false) { return Http.badRequest(Json.peekDecodeError()); }
    return Http.ok(Json.encode(data));
  }
}
""")
    entry = work / "main.nx"
    entry.write_text(CONTRACT["BASE"]["SERVER"])
    ir = work / "app.ll"
    run(work, sdk / "bin/naxus-compiler", "compile", entry, sdk / "packages", ir)
    code = ir.read_text()
    assert code.count("define internal i32 @json.read(") == 1
    assert code.count("call i64 @nx_app_decode_checked(") == 5
    assert code.count("call i64 @nx_app_decode_tree(") == 1
    assert code.count("ptrtoint (ptr @json.read to i64)") == 5
    assert code.count("define internal %row.JsonIntegerResult @JsonInteger.readSigned$") == 1
    assert "@nx_app_decode(" not in code
    expected = '{"id":"s","label":"初","n":-2,"enabled":true,"ratio":1.25,"tags":[]}'
    for profile, _ in NATIVE["PROFILES"]:
        flags = ["--release"] if profile == "release" else []
        with CONTRACT["server"](work, sdk, profile, flags) as post:
            whole = '{"items":[{"n":1},{"n":-2}],"total":2}'
            for malformed in ('null', '{}', '[null]', '[{}]', '[{"n":"1"}]', '[{"n":1},{"n":2.3}]',
                              '[{"n":2147483648}]', '[{"n":1,"other":0}]'):
                post("group", '{"items":' + malformed + ',"total":2}', 400, "$json")
                post("group", whole, 200, whole)
            post("group", '{"items":[],"total":0}', 200, '{"items":[],"total":0}')
            for path in ("declared", "request"):
                post(path, '{}', 400, "id" if path == "request" else "$json")
                post(path, '{"id":"k"}', 200, '{"id":"k","label":"initial"}')
                post(path, '{"id":"k","label":null}', 400, "label" if path == "request" else "$json")
                post(path, '{"id":"k","label":0}', 400, "$type.label" if path == "request" else "$json")
                post(path, '{"id":"k","label":""}', 200, '{"id":"k","label":""}')
            for row in NATIVE["CASES"]:
                raw = '{"n":' + row["token"] + '}'
                for path, column in (("integer", "int_after_i32"), ("wide", "i64")):
                    result = row[column]
                    if result in ("syntax", "fraction", "range"):
                        post(path, raw, 400, "$json")
                    else:
                        post(path, raw, 200, '{"n":' + result + '}')
                result = row["i64"]
                if result in ("syntax", "fraction", "range"):
                    post("wide-list", raw, 400, "$json")
                else:
                    post("wide-list", raw, 200, '[{"n":' + result + '}]')
            post("wide-list", '{}', 200, '[{"n":-9007199254740993}]')
            print(profile, len(NATIVE["CASES"]), "wide-list + default round trips OK")
            post("wide-list", '{"n":9223372036854775808}', 400, "$json")
            for token in ("-9223372036854775808", "9007199254740993", "9223372036854775807"):
                raw = '{"n":' + token + '}'
                post("wide-list", raw, 200, "[" + raw + "]")
            post("wide", '{}', 200, '{"n":-9007199254740993}')
            for raw in ('{}', '{"id":null}', '{"id":"s","n":null}',
                        '{"id":"s","tags":null}', '{"id":"s","tags":["good",42]}'):
                post("settings", raw, 400, "$json")
            post("settings", '{"id":"s"}', 200, expected)
            post("settings", '{"id":"s","label":null}', 200, expected.replace('"初"', 'null'))
            post("settings", expected, 200, expected)
        print(profile, len(NATIVE["CASES"]), "Native HTTP decimal tokens, defaults and required fields OK")
    tracked(work, sdk, code)
    plans(work, sdk)
    other = CONTRACT["materialize"](root / "mutant", "native")
    for name in ("demo-controller.nx", "group.nx", "amount.nx", "settings.nx", "wide.nx", "entry.nx"):
        shutil.copyfile(work / name, other / name)
    with CONTRACT["server"](other, changed, "release", ["--release"]) as post:
        post("integer", '{"n":7}', 400, "$json")
    print("Native HTTP uses the changed reader too")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        if sys.argv[2:] == ["--write"]:
            tables(root, sdk, True)
            raise SystemExit(0)
        tables(root, sdk)
        edges(sdk)
        unused(root, sdk)
        changed = negative(root, sdk)
        js_negative(root, sdk, changed)
        application(root, sdk, changed)
