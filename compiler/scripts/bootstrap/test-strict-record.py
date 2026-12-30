"""Exercise strict records and exact JSON integers on both targets."""
import csv
from pathlib import Path
import runpy
import shutil
import sys
import os
from tempfile import TemporaryDirectory

BASE = runpy.run_path(str(Path(__file__).with_name("test-json-record.py")))
run = BASE["run"]
JS = r'''import { Catalog } from "./catalog.nx";
import { Problem } from "./problem.nx";
class App {
  run() {
    let result = Json.decodeStrict<Catalog>('{"total":9007199254740993,"items":[{"child":{"name":null},"tags":["old"]}]}');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    console.log(result.total);
    let copy = result.items[0];
    result.items.add(copy);
    copy.tags.add("updated");
    console.log(result.items[0].tags.length());
    console.log(result.items[1].tags.length());
    result.items[0] = copy;
    copy.tags.add("other");
    console.log(result.items[0].tags.length());
    console.log(result.items[0].tags[1]);
    console.log(result.items[1].tags.length());
    if (result.items[0].child.name.isNull == false) { return 1.0; }
    let missing = Json.decodeStrict<Catalog>('{"items":[{"tags":[],"child":{} }],"total":0}');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    if (missing.items[0].child.name.isNull == false) { return 1.0; }
    let bad = Json.decodeStrict<Catalog>('{"items":[{"tags":[],"child":{"name":123} }],"total":0}');
    console.log(Json.peekDecodeError());
    let message = Json.decodeStrict<Problem>('{"params":{"n":1.2300E+2,"s":"123","big":9007199254740993}}');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    if (message.params.present == false) { return 1.0; }
    for (let i = 0; i < message.params.entries.length(); i = i + 1) {
      console.log(message.params.entries[i].key);
      console.log(message.params.entries[i].kind);
      console.log(message.params.entries[i].value);
    }
    let absent = Json.decodeStrict<Problem>('{}');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    if (absent.params.present) { return 1.0; }
    return 0.0;
  }
}
'''
EXPECTED = ["9007199254740993", "1", "1", "2", "updated", "1", "items[0].child.name",
            "n", "number", "1.2300E+2", "s", "string", "123", "big", "number", "9007199254740993"]
DEFAULTS = r'''import { Preferences } from "./preferences.nx";
class App {
  run() {
    let a = Json.decodeStrict<Preferences>('{"required":"yes"}');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    console.log(a.total, a.label, a.tags[0], a.child.name.text);
    if (a.visible == false) { return 1.0; }
    a.tags.add("changed");
    let b = Json.decodeStrict<Preferences>('{"required":"yes"}');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    console.log(b.tags.length());
    let c = Json.decodeStrict<Preferences>('{"required":"","total":0,"visible":false,"label":"","tags":[],"child":{"name":null}}');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    if (c.visible) { return 1.0; }
    if (c.child.name.isNull == false) { return 1.0; }
    console.log(c.total, c.label.length(), c.tags.length());
    let missing = Json.decodeStrict<Preferences>('{}');
    console.log(Json.peekDecodeError());
    let invalid = Json.decodeStrict<Preferences>('{"required":"yes","label":null}');
    console.log(Json.peekDecodeError());
    let wrong = Json.decodeStrict<Preferences>('{"required":"yes","total":"12"}');
    console.log(Json.peekDecodeError());
    return 0.0;
  }
}
'''
CONTROLLER = '''import { Controller, Get, HttpResponse } from "@naxus/http";
import { Catalog } from "./catalog.nx";
import { Entry } from "./entry.nx";
import { Details } from "./details.nx";

@Controller("/api")
class DemoController {
  @Get("/demo")
  list() {
    let data = new Catalog { items: new List<Entry> {}, total: 9007199254740993 };
    let item = new Entry { child: new Details { name: null }, tags: new List<string> {} };
    item.tags.add("old");
    data.items.add(item);
    data.items.add(item);
    item.tags.add("updated");
    data.items[0] = item;
    item.tags.add("other");
    let saved = data.items[1];
    saved.tags.add("independent");
    return new HttpResponse { status: 200.0, body: Json.encode(data), contentType: "application/json" };
  }
}
'''


def check(work, sdk):
    cli = sdk / "bin/naxus"
    entry = work / "main.nx"
    (work / "catalog.nx").write_text('import { Entry } from "./entry.nx";\nstruct Catalog { items: List<Entry>; total: i64; }')
    (work / "entry.nx").write_text('import { Details } from "./details.nx";\nstruct Entry { tags: List<string>; child: Details; }')
    details = work / "details.nx"
    details.write_text("struct Details { name?: string; }")
    (work / "problem.nx").write_text("struct Problem { params?: JsonParams; }")
    BASE["project"](work, "js")
    entry.write_text(JS)
    for profile in ("debug", "release"):
        run(work, cli, "build", *(["--release"] if profile == "release" else []))
        module = work / "out" / profile / "main.mjs"
        assert module.read_text().count("function nxJsonStrict(") == 1
        p = run(work, "node", module)
        assert p.stdout.splitlines() == EXPECTED, p
    details.write_text('struct Details { name?: string = "初"; }')
    (work / "preferences.nx").write_text('''import { Details } from "./details.nx";
struct Preferences {
  required: string;
  visible: boolean = true;
  total: i64 = 9007199254740993;
  label: string = "京都";
  tags: List<string> = new List<string> { "青" };
  child: Details = new Details {};
}''')
    entry.write_text(DEFAULTS)
    for profile in ("debug", "release"):
        run(work, cli, "build", *(["--release"] if profile == "release" else []))
        p = run(work, "node", work / "out" / profile / "main.mjs")
        assert p.stdout.splitlines() == ["9007199254740993", "京都", "青", "初", "1", "0", "0", "0",
                                         "required", "label", "total"], p
    entry.write_text(JS)
    for field in ("name?: int;", "name: double;", "name?: List<string>;", "name: Details;"):
        details.write_text("struct Details { " + field + " }")
        run(work, cli, "check", ok=False)
    details.write_text("struct Details { name?: string; }")
    BASE["project"](work, "native")
    run(work, cli, "check", ok=False)
    entry.write_text(BASE["SERVER"])
    controller = work / "demo-controller.nx"
    controller.write_text(CONTROLLER)
    ir = work / "tree.ll"
    run(work, sdk / "bin/naxus-compiler", "compile", entry, sdk / "packages", ir)
    run(work, "llvm-as", ir, "-o", os.devnull)
    for op in ("copy_record", "push_record", "replace_record", "encode_tree"):
        assert "@nx_app_" + op in ir.read_text(), op
    for profile in ("debug", "release"):
        run(work, cli, "build", *(["--release"] if profile == "release" else []))
    for invalid in ["data.items.add(1);", "data.items[0] = 1;", 'data.items["x"] = item;']:
        controller.write_text(CONTROLLER.replace("data.items[0] = item;", invalid))
        run(work, cli, "check", ok=False)
    print("JS copies, nullable text, typed parameters, diagnostics, Native nested IR and refusal cases OK")


# All tokens and expectations are literal text, including the quotes in "5".
FIXTURE = Path(__file__).with_name("fixtures") / "json-integer"
with (FIXTURE / "cases.tsv").open(encoding="utf-8") as cases:
    INTEGERS = list(csv.DictReader(cases, delimiter="\t", quoting=csv.QUOTE_NONE))
assert len({row["token"] for row in INTEGERS}) == len(INTEGERS) >= 90


def integer_module(work, sdk):
    shutil.copyfile(FIXTURE / "integer-probe.nx", work / "integer-probe.nx")
    calls = [f"    this.probe.token('{row['token']}');" for row in INTEGERS]
    invalid = [("", 0, 0), ("1", -1, 1), ("12", 2, 1), ("1", 0, 2),
               ("1e2", 0, 2), (" 1", 0, 2), ("1 ", 0, 2), ("7", 2, 3),
               ("--2", 0, 3), ("1e--2", 0, 5), ("1e++2", 0, 5), ("-.5", 0, 3)]
    calls.extend(f"    this.probe.read('{text}', {start}, {end});" for text, start, end in invalid)
    (work / "main.nx").write_text('''import { IntegerProbe } from "./integer-probe.nx";
class App {
  constructor(private probe: IntegerProbe) {}
  run() {
''' + "\n".join(calls) + '''
    this.probe.reuse();
    return 0.0;
  }
}
''')
    columns = ("int_after_i32", "int_after_i32", "i64")
    for target in ("native", "js"):
        BASE["project"](work, target)
        run(work, sdk / "bin/naxus", "check")
        for profile in ("debug", "release"):
            run(work, sdk / "bin/naxus", "build", *(["--release"] if profile == "release" else []))
            out = work / "out" / profile
            command = [out / "probe"] if target == "native" else ["node", out / "main.mjs"]
            lines = run(work, *command).stdout.splitlines()
            index = 0
            for row in INTEGERS:
                for source in ("token", "span"):
                    for column in columns:
                        assert lines[index] == row[column], (
                            target, profile, source, row["token"], column, row[column], lines[index])
                        index += 1
            assert lines[index:] == ["syntax"] * (len(invalid) * len(columns)) + [
                "9007199254740993", "fraction", "0", "range", "-17"], (target, profile, lines[index:])
            print(target, profile, len(INTEGERS), "JSON numbers, spans, target ranges and reuse OK")


def integers(work, sdk, kind, column, field):
    runtime = sdk / "runtime"
    decoder = work / "integers.c"
    decoder.write_text(r'''#include "naxus_application.h"
#include <stdio.h>
Word nx_application_body(Context *c) {
    static const Text name = {"number", 6};
    static const Field schema[] = {{&name, 0, FIELD_KIND}};
    Word *row = (Word *)nx_app_decode(c, (Word)c->request->body, (Word)schema, 1);
    if (c->valid) printf("%lld\n", (long long)row[0]);
    else puts("invalid");
    return 0;
}
int main(int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        Text json = {argv[i], strlen(argv[i])};
        Request request = {.body = &json};
        if (nx_app_invoke(&request, NULL)) return 1;
    }
    return 0;
}
''')
    BASE["project"](work, "js")
    (work / "amount.nx").write_text(f"struct Amount {{ number: {kind}; }}")
    calls = []
    inputs = ['{"number":' + row["token"] + '}' for row in INTEGERS]
    for i, raw in enumerate(inputs):
        calls.append(f"""let value{i} = Json.decodeStrict<Amount>('{raw}');
    if (Json.peekDecodeOk()) {{ console.log(value{i}.number); }} else {{ console.log("invalid"); }}""")
    (work / "main.nx").write_text('import { Amount } from "./amount.nx";\nclass App { run() {\n    ' +
                                 "\n    ".join(calls) + "\n    return 0.0;\n  }\n}\n")
    expected = ["invalid" if row[column] in ("syntax", "fraction", "range") else row[column]
                for row in INTEGERS]
    for profile, opt in (("debug", "-O0"), ("release", "-O2")):
        run(work, sdk / "bin/naxus", "build", *(["--release"] if profile == "release" else []))
        module = work / "out" / profile / "main.mjs"
        run(work, *BASE["CLANG"], opt, f"-DFIELD_KIND={field}", "-I", runtime, decoder,
            *(runtime / f"naxus_{name}.c" for name in ("application", "application_json", "json", "rt", "list", "map")),
            "-lm", "-o", work / "integers")
        for result in (run(work, "node", module), run(work, work / "integers", *inputs)):
            assert result.stdout.splitlines() == expected, (profile, result)
        print(profile, len(expected), "exact integer cases matched on JS and Native")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    with TemporaryDirectory() as tmp:
        sdk = Path(sys.argv[1]).resolve()
        integer_module(Path(tmp).resolve(), sdk)
        check(Path(tmp).resolve(), sdk)
        for kind, column, field in (("int", "int_after_i32", 1), ("i32", "int_after_i32", 1), ("i64", "i64", 17)):
            case = Path(tmp).resolve() / kind
            case.mkdir()
            integers(case, sdk, kind, column, field)
