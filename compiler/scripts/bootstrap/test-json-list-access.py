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


def check_reports(work, sdk):
    # Rust and worker exceptions start at 11. TruncatedSample in the Rust
    # PCM example is 13, and negative reports already belong to async I/O.
    probe = work / "reports.c"
    probe.write_text("""void naxus_report_error(int);
int main(void) {
    naxus_report_error(11);
    naxus_report_error(13);
    naxus_report_error(14);
    naxus_report_error(-13);
    return 0;
}
""")
    generic = "naxus: unhandled error\n"
    for profile, opt in LIST["PROFILES"]:
        for events in (False, True):
            app = work / "reports"
            run(work, "clang", opt, *(["-DNX_ASYNC_EVENTS"] if events else []),
                probe, sdk / "runtime/naxus_console.c", "-o", app)
            result = run(work, app)
            expected = generic * 3 + ("naxus: AsyncIoError\n" if events else generic)
            assert result.stdout == "" and result.stderr == expected, result
        source = LIST["ROOT"] / "examples/io/pcm/main.nx"
        out = work / (profile + "-pcm")
        run(work, sdk / "bin/naxus-compiler", "build", source, sdk, out,
            *(["--release"] if profile == "release" else []))
        (work / "audio.pcm").write_bytes(b"\x01")
        result = run(work, out / "naxus", ok=False)
        assert result.stdout == "" and result.stderr == generic, result
        (work / "audio.pcm").write_bytes(b"\x00\x80\x01\x00\xff\x7f")
        result = run(work, out / "naxus")
        assert result.stdout == "3\n32768\n" and result.stderr == "", result
        print(profile, "user and async reports, truncated and valid PCM passed")


def check(work, sdk):
    check_reports(work, sdk)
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
    # A program with workers chooses the error after cleanup and joining.
    (work / "detail.nx").write_text("struct Detail { code: int; }")
    threaded = "import { Detail } from './detail.nx';\n" + ENTRY
    (work / "main.nx").write_text(threaded.replace("let rows =", """if (args[1] == "worker") {
      Thread.scope(scope => { scope.spawn(() => { throw new Detail { code: 7 }; }); });
    }
    Thread.scope(scope => {
      let job = scope.spawn(() => { return 7; });
      console.log(job.join());
    });
    let rows ="""))
    for profile, _ in LIST["PROFILES"]:
        exe, ir = LIST["build"](work, sdk, profile, "threaded")
        assert "@discard.worker" in ir
        result = run(work, exe, GOOD, "worker", ok=False)
        assert result.stdout == "" and result.stderr == "naxus: unhandled error\n", result
        for op in ("length", "parameter"):
            result = run(work, exe, BAD[0], op, ok=False)
            assert result.stdout == "7\nbad\n8\n" and result.stderr == "naxus: TypeError\n", result
        print(profile, "worker exception, direct and propagated list errors passed")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    with TemporaryDirectory() as tmp:
        check(Path(tmp), Path(sys.argv[1]).resolve())
