"""A failed JSON list is observable but cannot be used as a receiver."""
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory

LIST = runpy.run_path(str(Path(__file__).with_name("test-json-list-integers.py")))
run = LIST["run"]
ENTRY = """import { Process } from '@naxus/process/process';
import { Item } from './item.nx';
class App {
  constructor(private process: Process) {}

  size(input: List<Item>): int { return input.length(); }

  run() {
    let args = this.process.args();
    let rows = Json.decode<List<Item>>(args[0]);
    if (Json.peekDecodeOk()) { console.log("ok"); }
    else { console.log("bad"); }
    let next = Json.decode<List<Item>>('[{"name":"next","n":8}]');
    if (Json.peekDecodeOk() == false) { return 2.0; }
    console.log(next[0].n);
    if (args[1] == "length") { console.log(rows.length()); }
    if (args[1] == "index") { console.log(rows[0].n); }
    if (args[1] == "parameter") { console.log(this.size(rows)); }
    if (args[1] == "add") {
      rows.add(new Item { name: "appended", n: 3 });
      console.log(rows.length());
    }
    let alias = rows;
    if (args[1] == "alias") { console.log(alias.length()); }
    return 0.0;
  }
}
"""
GOOD = '[{"name":"first","n":7}]'
BAD = ('[{"name":"first","n":7},null]', '[{"name":"bad","n":1.25}]', '[')


def check(work, sdk):
    LIST["BASE"]["project"](work, "native")
    (work / "item.nx").write_text("struct Item { name: string; n: int; }")
    # pop() on an owning row is already rejected before code generation.
    (work / "main.nx").write_text(ENTRY.replace("let alias = rows;", "let last = rows.pop(); let alias = rows;"))
    refused = run(work, sdk / "bin/naxus-compiler", "check", work / "main.nx", sdk / "packages", ok=False)
    assert "unsupported owned pop" in refused.stderr + refused.stdout, refused
    # The original reproducer uses a literal, without Process or a second decode.
    (work / "main.nx").write_text("""import { Item } from './item.nx';
class App {
  run() {
    let rows = Json.decode<List<Item>>('[{"name":"a","n":1},{"name":"b","n":"1"}]');
    if (Json.peekDecodeOk()) { return 2.0; }
    console.log(rows.length());
    return 0.0;
  }
}
""")
    for profile, _ in LIST["PROFILES"]:
        exe, _ = LIST["build"](work, sdk, profile, "literal")
        result = run(work, exe, ok=False)
        assert result.stdout == "" and result.stderr == "naxus: TypeError\n", result
    (work / "main.nx").write_text(ENTRY)
    for profile, opt in LIST["PROFILES"]:
        exe, ir = LIST["build"](work, sdk, profile, "access")
        tracked, env = LIST["tracked_program"](work, sdk, ir, opt)
        for binary in (exe, tracked):
            cleanup = "" if binary == exe else "remaining=0 live=0\n"
            for raw, op, expected in (("[]", "length", "ok\n8\n0\n"), (BAD[0], "skip", "bad\n8\n")):
                result = run(work, binary, raw, op, env=env)
                assert result.stdout == expected and result.stderr.endswith(cleanup), result
            for op, value in (("length", 1), ("index", 7), ("parameter", 1), ("alias", 1), ("add", 2)):
                result = run(work, binary, GOOD, op, env=env)
                assert result.stdout == f"ok\n8\n{value}\n" and result.stderr.endswith(cleanup), result
                for raw in BAD:
                    result = run(work, binary, raw, op, ok=False, env=env)
                    assert result.stdout == "bad\n8\n", result
                    assert result.stderr.startswith("naxus: TypeError\n") and result.stderr.endswith(cleanup), result
        print(profile, "empty, failed, valid, reuse and 15 invalid list operations passed with ASan")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    with TemporaryDirectory() as tmp:
        check(Path(tmp), Path(sys.argv[1]).resolve())
