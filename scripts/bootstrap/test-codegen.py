"""Execute Naxus-generated IR independently of the Stage 0 driver."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
STAGE0 = ROOT / "target/debug/naxus"
PROJECT = ROOT / "naxus-compiler"


def run(*args, status=0):
    p = subprocess.run(args, text=True, capture_output=True, timeout=30)
    assert p.returncode == status, (args, p.returncode, p.stdout, p.stderr)
    return p.stdout


def execute(binary, entry, tmp, name, status, stdout, *runtime):
    ir = tmp / (name + ".ll")
    run(STAGE0, "check", entry)
    run(binary, "check", entry, ROOT / "packages")
    run(binary, "compile", entry, ROOT / "packages", ir)
    run("llvm-as", ir, "-o", "/dev/null")
    for level in ("-O0", "-O2"):
        exe = tmp / (name + level)
        run("clang", "-Wno-override-module", level, ir, *runtime, "-o", exe)
        assert run(exe, status=status) == stdout
    return ir.read_text()


def check_decimal_indices(binary, tmp):
    # Cover every digit pair, zero padding and transitions across powers of ten.
    (tmp / "numbers.nx").write_bytes((PROJECT / "src/codegen/llvm/numbers.nx").read_bytes())
    entry = tmp / "main.nx"
    indices = [100, 101, 109, 999, 1000, 10001, 1000000, 2147483647]
    entry.write_text("import { Numbers } from './numbers.nx';\n"
                     "class App { constructor(private numbers: Numbers) {} run() {\n"
                     "for (let i = 0; i < 100; i = i + 1) { console.log(this.numbers.decimal(i)); }\n"
                     + "".join(f"console.log(this.numbers.decimal({n}));\n" for n in indices)
                     + "return 0.0; } }")
    ir, exe = tmp / "decimal.ll", tmp / "decimal"
    run(binary, "compile", entry, ROOT / "packages", ir)
    run("clang", "-Wno-override-module", "-O2", ir, ROOT / "runtime/naxus_rt.c", "-o", exe)
    assert run(exe).splitlines() == [str(n) for n in [*range(100), *indices]]


def check_scopes(tmp):
    from scripts.compatibility.compat import survey

    def prefix(scope):
        if not scope:
            return ""
        return ("import { Scoped } from '@naxus/di/scoped'; "
                f"import {{ {scope} }} from './{scope.lower()}.nx';\n@Scoped({scope})\n")

    for owner, dependency, expected in [("", "One", "reject-match"), ("Two", "One", "reject-match"),
                                        ("One", "One", "compile-match"), ("One", "", "compile-match")]:
        folder = tmp / (owner + "-" + dependency)
        folder.mkdir()
        main = folder / "main.nx"
        main.write_text("import { Service } from './service.nx'; class App { run(){return 0.0;} }")
        for kind in ("One", "Two"):
            (folder / (kind.lower() + ".nx")).write_text("class " + kind + " {}")
        (folder / "dependency.nx").write_text(prefix(dependency) + "class Dependency {}")
        (folder / "service.nx").write_text(
            "import { Dependency } from './dependency.nx'; " + prefix(owner)
            + "class Service { constructor(private dep: Dependency) {} }")
        result = survey("scope", main, folder)
        assert set(result["status"].values()) == {expected}, result


def check_signatures(binary, tmp):
    # The same receiver is reached from two branches. The second caller
    # needs both overloads and the inferred result of an earlier method.
    (tmp / "leaf.nx").write_text("""
class Leaf {
  read(n: int): int { return n + 1; }
  read(n: double): double { return n + 2.0; }
  answer() { return this.read(18); }
}
""")
    for name, expr in [("Left", "this.leaf.read(21.0)"), ("Right", "double(this.leaf.answer())")]:
        (tmp / (name.lower() + ".nx")).write_text(
            "import { Leaf } from './leaf.nx'; class " + name
            + " { constructor(private leaf: Leaf) {} value(): double { return " + expr + "; } }")
    main = tmp / "main.nx"
    main.write_text("""
import { Left } from './left.nx';
import { Right } from './right.nx';
class App {
  constructor(private left: Left, private right: Right) {}
  run() { return this.left.value() + this.right.value(); }
}
""")
    ir = execute(binary, main, tmp, "diamond", 42, "", ROOT / "runtime/naxus_rt.c")
    assert ir.count("define internal i64 @Leaf.answer") == 1
    assert ir.count("define internal i64 @Leaf.read") == 1
    assert ir.count("define internal double @Leaf.read") == 1
    second = tmp / "right.nx"
    second.write_text(second.read_text().replace("double(this.leaf.answer())", "this.leaf.read(true)"))
    run(STAGE0, "check", main, status=1)
    run(binary, "check", main, ROOT / "packages", status=1)


def check_index_collisions(binary, tmp):
    # Both ends of each lookup chain have identical lengths and suffixes.
    # Four entries per receiver also exercise the large member table.
    imports, params = [], []
    for i in range(100, 236):
        name = f"Item{i}sharedname"
        path = name.lower() + ".nx"
        imports.append(f"import {{ {name} }} from './{path}';")
        params.append(f"private f{i}key: {name}")
        (tmp / path).write_text(
            f"class {name} {{ value(x: int): int {{ return x + {i - 100}; }} }}")
    main = tmp / "main.nx"
    program = ("\n".join(imports) + "\nclass App { constructor(" + ", ".join(params)
               + ") {} run() { return double(this.f100key.value(1) + this.f235key.value(1)); } }")
    main.write_text(program)
    execute(binary, main, tmp, "collisions", 137, "", ROOT / "runtime/naxus_rt.c")
    for invalid in (program.replace("this.f100key", "this.f999key"),
                    program.replace("item100sharedname.nx", "item235sharedname.nx")):
        main.write_text(invalid)
        run(STAGE0, "check", main, status=1)
        run(binary, "check", main, ROOT / "packages", status=1)


def check(binary, tmp):
    main = tmp / "main.nx"
    for index, (expr, code) in enumerate([("7.0", 7), ("2.0 + 3.0", 5), ("2.0 + (1.0 + 9.0)", 12)]):
        main.write_text("class App { run() { return " + expr + "; } }")
        ir = execute(binary, main, tmp, str(index), code, "")
        assert ir.count("fadd double") == expr.count("+")
    execute(binary, ROOT / "examples/main.nx", tmp, "original", 0, "naxus\n")
    main.write_text("import { Demo } from './demo.nx'; class App { constructor(private d: Demo) {} run() { return this.d.title(); } }")
    service = tmp / "demo.nx"
    service.write_text('class Demo { title(): string { return "言語"; } }')
    execute(binary, main, tmp, "injected", 0, "言語\n")
    service.write_text("class Demo { title(): double { return 3.0 + 6.0; } }")
    execute(binary, main, tmp, "numeric", 9, "")
    main.write_text("class App { run() { return unknown; } }")
    ir = tmp / "error.ll"
    for command in ("check", "compile"):
        output = [ir] if command == "compile" else []
        run(STAGE0, command, main, *(["-o", ir] if output else []), status=1)
        result = run(binary, command, main, ROOT / "packages", *output, status=1)
        assert result.splitlines() == [str(main), "1", "28", "未定義の変数です: unknown（class App.run()）"]
        assert not ir.exists()
    for source in ['class App { run() { return 1.0 + "x"; } }',
                   'class App { run(): double { return "x"; } }',
                   'class App { run() { return this.nope.title(); } }']:
        main.write_text(source)
        run(binary, "compile", main, ROOT / "packages", ir, status=1)
        assert not ir.exists()


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        check_scopes(Path(tmp).resolve())
    for profile in ("debug", "release"):
        with TemporaryDirectory() as tmp:
            binary = PROJECT / "out" / profile / "naxus"
            check(binary, Path(tmp).resolve())
            check_decimal_indices(binary, Path(tmp).resolve())
            check_signatures(binary, Path(tmp).resolve())
            check_index_collisions(binary, Path(tmp).resolve())
        print(f"{profile}: llvm-as, native O0/O2, DI, diagnostics and no IR on failure passed")
