"""Exercise the same exception boundary as a long-lived caller, without tooling."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


def check(sdk):
    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        (work / "main.nx").write_text("""import { Reader } from './reader.nx';
class App {
  constructor(private reader: Reader) {}
  run() {
    for (let i = 0; i < 4; i = i + 1) {
      let code = this.reader.handle(i);
      console.log(code);
    }
    return 0.0;
  }
}
""")
        # Reader imports Fault itself. Problem is private to the injected
        # producer and interceptor. Both forms require the same typed layout.
        (work / "source.nx").write_text("""import { Problem } from './problem.nx';
class Source {
  fail(i: int): int {
    if (i == 1) { throw new Problem { phase: "value", offset: 42 }; }
    return 0;
  }
}
""")
        (work / "reader.nx").write_text("""import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Files } from '@naxus/io/files';
import { Source } from './source.nx';
import { Fault } from './fault.nx';
import { Fallback } from './fallback.nx';
class Reader {
  constructor(private fallback: Fallback, private files: Files, private source: Source) {}
  @UseInterceptor(Fallback)
  handle(i: int): int {
    if (i == 0) { throw new Fault { phase: "line", offset: 21 }; }
    if (i == 1) { return this.source.fail(i); }
    if (i == 2) { console.log(this.files.readText("missing")); }
    return 4;
  }
}
""")
        for name in ("Fault", "Problem"):
            (work / f"{name.lower()}.nx").write_text("struct " + name + " { phase: string; offset: int; }\n")
        handler = work / "fallback.nx"
        code = """import { Interceptor } from '@naxus/di/interceptor';
import { IoError } from '@naxus/io/io-error';
import { Fault } from './fault.nx';
import { Problem } from './problem.nx';
@Interceptor()
class Fallback {
  error(e: IoError): int { console.log(e.path); return 3; }
  error(e: Problem): int { console.log(e.phase); console.log(e.offset); return 2; }
  error(e: Fault): int { console.log(e.phase); console.log(e.offset); return 1; }
}
"""
        handler.write_text(code)
        driver = sdk / "bin/naxus-compiler"
        for mode in ("debug", "release"):
            dest = work / mode
            subprocess.run([driver, "build", work / "main.nx", sdk, dest,
                            *(["--release"] if mode == "release" else [])], cwd=work, check=True, timeout=30)
            result = subprocess.run([dest / "naxus"], cwd=work, capture_output=True, text=True, timeout=10)
            assert result.returncode == 0 and result.stdout == "line\n21\n1\nvalue\n42\n2\nmissing\n3\n4\n", result
        handler.write_text(code.replace("Fault): int", "Fault): string").replace("return 1", 'return "bad"'))
        result = subprocess.run([driver, "check", work / "main.nx", sdk / "packages"], cwd=work,
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 1 and "incompatible error handler" in result.stdout, result
    print("Method recovery selected two typed errors, released IO payloads and continued in both profiles")
