"""Use arbitrary DTO names to exercise strict decode, tree encode and copies."""
from pathlib import Path
import runpy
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
    let bad = Json.decodeStrict<Catalog>('{"items":[{"tags":[],"child":{} }],"total":0}');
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
CONTROLLER = '''import { Controller } from "@naxus/http/controller";
import { Get } from "@naxus/http/get";
import { HttpResponse } from "@naxus/http/http-response";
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
    (work / "catalog.nx").write_text('import { Entry } from "./entry.nx";\nstruct Catalog { items: List<Entry>; total: int; }')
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


# Feed the same decimal lexemes to the generated JS and the actual Native
# application decoder. Do not round the expected results through a float.
INTEGERS = {
    "0": 0, "-0": 0, "1.0": 1, "1e2": 100, "-12.30e1": -123, "1.20e+1": 12,
    "9007199254740991": 9007199254740991, "9007199254740992": 9007199254740992,
    "9007199254740993": 9007199254740993, "9223372036854775807": 9223372036854775807,
    "-9223372036854775808": -9223372036854775808, "92233720368547758070e-1": 9223372036854775807,
    "-92233720368547758080e-1": -9223372036854775808, "1" + "0" * 512 + "e-512": 1,
    "0e99999999999999999": 0, "1.00000000000000001": None, "1.25": None, "1e-400": None,
    "9223372036854775808": None, "-9223372036854775809": None, "1e999999999999999999": None,
    "1e-99999999999999999": None, "1.0e": None, "01": None, "0x10": None, "1.": None, '"5"': None,
}


def integers(work, sdk):
    runtime = sdk / "runtime"
    decoder = work / "integers.c"
    decoder.write_text(r'''#include "naxus_application.h"
#include <stdio.h>
Word nx_application_body(Context *c) {
    static const Text name = {"number", 6};
    static const Field schema[] = {{&name, 0, 1}};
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
    (work / "amount.nx").write_text("struct Amount { number: int; }")
    calls = []
    inputs = ['{"number":' + token + '}' for token in INTEGERS]
    for i, raw in enumerate(inputs):
        calls.append(f"""let value{i} = Json.decodeStrict<Amount>('{raw}');
    if (Json.peekDecodeOk()) {{ console.log(value{i}.number); }} else {{ console.log("invalid"); }}""")
    (work / "main.nx").write_text('import { Amount } from "./amount.nx";\nclass App { run() {\n    ' +
                                 "\n    ".join(calls) + "\n    return 0.0;\n  }\n}\n")
    expected = ["invalid" if v is None else str(v) for v in INTEGERS.values()]
    for profile, opt in (("debug", "-O0"), ("release", "-O2")):
        run(work, sdk / "bin/naxus", "build", *(["--release"] if profile == "release" else []))
        module = work / "out" / profile / "main.mjs"
        run(work, *BASE["CLANG"], opt, "-I", runtime, decoder,
            *(runtime / f"naxus_{name}.c" for name in ("application", "json", "rt", "list", "map")),
            "-lm", "-o", work / "integers")
        for result in (run(work, "node", module), run(work, work / "integers", *inputs)):
            assert result.stdout.splitlines() == expected, (profile, result)
        print(profile, len(expected), "exact integer cases matched on JS and Native")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        sdk = Path(sys.argv[1]).resolve()
        check(Path(tmp).resolve(), sdk)
        integers(Path(tmp).resolve(), sdk)
