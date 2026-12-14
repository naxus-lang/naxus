"""Check work done by generated code independently of compiler and startup time."""
from pathlib import Path
from shutil import copytree
from subprocess import run
from tempfile import TemporaryDirectory
import sys

clang = ["xcrun", "clang"] if sys.platform == "darwin" else ["clang"]


def measure(root, source, expected):
    main, ir, exe = root / "main.nx", root / "test.ll", root / "test"
    main.write_text(source)
    run(["target/release/naxus", "compile", main, "-o", ir], check=True)
    run([*clang, "-O2", "-Wno-override-module", ir, "scripts/string-metrics.c",
         "runtime/naxus_list.c", "runtime/naxus_json.c", "runtime/naxus_map.c",
         "-o", exe], check=True)
    result = run([exe], capture_output=True, text=True, check=True)
    assert result.stdout == expected, result
    return tuple(map(int, result.stderr.split()))


short = """import { Lexer } from './lexer.nx';
import { TokenKind } from './token-kind.nx';
class App {
  constructor(private lexer: Lexer) {}
  run() {
    let tokens = this.lexer.tokenize("INPUT");
    if (tokens.length() != COUNT + 1) { return 1.0; }
    for (let i = 0; i < COUNT; i = i + 1) {
      if (tokens[i].kind != TokenKind.Identifier) { return 2.0; }
      if (tokens[i].offset != u64(i * 2)) { return 3.0; }
      if (tokens[i].text != "x") { return 4.0; }
    }
    if (tokens[COUNT].kind != TokenKind.Eof) { return 5.0; }
    if (tokens[COUNT].offset != u64(COUNT * 2)) { return 6.0; }
    return 0.0;
  }
}"""

with TemporaryDirectory(dir="out") as tmp:
    root = copytree("examples/compiler-mini", Path(tmp), dirs_exist_ok=True)
    app = (root / "main.nx").read_text()
    print("case size charAt concat concatBytes scalarWidths copiedBytes")
    for case in ("identifier", "tokens"):
        previous = None
        for n in (256, 512, 1024, 2048):
            if case == "identifier":
                text = "x" * n + " = 1 + 2"
                source = app.replace("let x = 1 + 2;", "let " + text + ";")
                expected = text + "\n"
            else:
                source = short.replace("INPUT", "x " * n).replace("COUNT", str(n))
                expected = ""
            stats = measure(root, source, expected)
            print(case, n, *stats)
            assert stats[0] == 0 and stats[3] > 0 and stats[4] > 0, stats
            if previous:
                assert stats[1] == previous[1], stats
                assert stats[3] <= previous[3] * 2 + 10, stats
                assert stats[4] <= previous[4] * 2 + 10, stats
            previous = stats
