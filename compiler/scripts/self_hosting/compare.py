"""Run both parsers in isolation. Only language errors are comparable results."""
from pathlib import Path
from .fixture import parser_fixture, rust_fixture, workspace_sdk
import subprocess

from .tree import normalize, tokens

PROJECT = Path("examples/compiler-mini/self").resolve()
ORACLE = Path("target/debug/examples/syntax-dump").resolve()


# v0.1.0-alpha.1, before moving implementation files to src/.
ALPHA = "1991c10e61e7031d3039a9dbe5b4239864167009"


def sources(base):
    # Discover each generation with its own loader. The independent Rust
    # token/AST oracle below still receives every file in both closures.
    old = rust_fixture(base / "legacy")
    sdk = workspace_sdk()
    result = {}
    for root, prefix, command, extra in (
        (old, "alpha2/", [ORACLE, "--sources"], []),
        (Path.cwd(), "", [sdk / "bin/naxus-compiler", "sources"], [Path.cwd() / "packages"]),
    ):
        files = set()
        for entry in ("examples/compiler-mini/self/src/main.nx", "src/main.nx"):
            listing = subprocess.check_output([*command, root / entry, *extra], text=True)
            reached = set(map(Path, listing.splitlines()))
            required = {root / entry, root / "src/syntax/parser/parser.nx", root / "src/syntax/lexer/lexer.nx"}
            if not prefix:
                required.add(root.parent / "tooling/src/main.nx")
            if not required <= reached:
                raise ValueError(f"missing parser inputs {required - reached}")
            files.update(reached)
        print(f"{prefix or 'workspace'} combined: {len(files)}", flush=True)
        for path in sorted(files):
            result[prefix + str(path.relative_to(root.parent))] = path.read_bytes().decode()
    return result


def alpha_sources():
    directory = "examples/compiler-mini/self"
    listing = subprocess.check_output(["git", "ls-tree", "--full-tree", "--name-only", ALPHA, directory + "/"])
    paths = [p for p in listing.decode().splitlines() if p.endswith(".nx") and not p.endswith("/input.nx")]
    if len(paths) != 10:
        raise ValueError("expected all ten Alpha implementation files")
    return {Path(p).name: subprocess.check_output(["git", "show", f"{ALPHA}:{p}"]).decode()
            for p in paths}


def build(compiler, base, profile, tokens_only=False):
    sandbox = base / ("lexer" if tokens_only else "project")
    project = sandbox / "example"
    if not project.exists():
        parser_fixture(sandbox)
    if tokens_only:
        # The example has no argv API. End the temporary entry point after its
        # token loop, so a broken parser cannot suppress or alter the lexer test.
        path = project / "src/main.nx"
        head, boundary, _ = path.read_text().partition('    console.log("AST");')
        if not boundary:
            raise ValueError("token output boundary missing")
        path.write_text(head + "    return 0.0;\n  }\n}\n")
    flags = ["--release"] if profile == "release" else []
    subprocess.run([compiler, "build", *flags], cwd=project, check=True, stdout=subprocess.DEVNULL)
    return sandbox / ".naxus/out/compiler-mini" / profile / "compiler-mini"


def run(program, cwd, *args):
    p = subprocess.run([program, *args], cwd=cwd, capture_output=True, text=True, timeout=10)
    if program == ORACLE and p.returncode == 2 and p.stderr.startswith("unsupported:"):
        raise NotImplementedError(p.stderr.strip())
    return p


def reference(base, tokens_only=False):
    p = run(ORACLE, base, *(["--tokens-only"] if tokens_only else []))
    if p.returncode or p.stderr:
        raise RuntimeError(f"syntax-dump failed ({p.returncode}): {p.stderr[:500]}")
    return p.stdout.splitlines()


def actual(exe, base, valid, tracked=False):
    p = run(exe, base)
    if p.returncode != int(not valid) or p.stderr != ("live=0\n" if tracked else ""):
        raise RuntimeError(f"{exe.name} exit={p.returncode} {p.stderr[:500]} {p.stdout[-180:]}")
    return p.stdout.splitlines()


def compare(expected, result, label):
    if expected != result:
        i = next((i for i, (a, b) in enumerate(zip(expected, result)) if a != b),
                 min(len(expected), len(result)))
        raise AssertionError(f"{label} row {i+1}: Rust {expected[i:i+2]} Naxus {result[i:i+2]}")


def check_tokens(compiler, base, files):
    exe = build(compiler, base, "debug", tokens_only=True)
    cases = [(name, src, True) for name, src in files.items()]
    cases += [("unfinished", "// 猫𠮷\r\n @X() \"a\" => [1.25, 2.] // end", True),
              ("lex error", "// 😀\n'猫", False)]
    for label, source, valid in cases:
        (base / "input.nx").write_bytes(source.encode())
        ref = reference(base, tokens_only=True)
        out = actual(exe, base, valid)
        compare(ref, tokens(source, out), label)
        if label == "unfinished":
            out[1] = str(int(out[1]) - 1)
            expect_difference(ref, tokens(source, out), "shifted scalar offset")
    # An unsupported projection must never be counted as an expected parse error.
    (base / "input.nx").write_text("class A { f() { return ~a; } }")
    try:
        reference(base, tokens_only=True)
    except NotImplementedError:
        pass
    else:
        raise AssertionError("missing unsupported-token status")
    print(f"tokens: {len(files)} files through EOF, incomplete syntax, lex error and offset control passed")


def expect_difference(expected, altered, label):
    try:
        compare(expected, altered, label)
    except AssertionError:
        return
    raise AssertionError(f"comparison missed {label}")


def check_imports(base, exe):
    # Compare only the AST section here. Token differences must not mask a
    # projection that forgets to include imports, names, paths or order.
    a = "import { X, Y } from './x.nx';"
    b = "import { Z } from './z.nx';"

    def ast(src):
        (base / "input.nx").write_text(src)
        ref = reference(base)
        out = normalize(src, actual(exe, base, True))
        compare(ref, out, "imports")
        return out[out.index("AST")+1:]

    for decl in ("struct S { value: int; }", "class App { run(){ return 1; } }"):
        original = ast(a + b + decl)
        for altered in (a, b + a, a.replace("X, Y", "Y, X") + b, a.replace("x.nx", "y.nx") + b):
            expect_difference(original, ast(altered + decl), "import name, path, order or omission")
        expect_difference(ast(a + decl), ast(decl), "missing entire import list")


def check_declarations(base, exe):
    # Strip the token stream: dropping an AST operand must be detectable on its own.
    def ast(src):
        (base / "input.nx").write_text(src)
        ref = reference(base)
        out = normalize(src, actual(exe, base, True))
        compare(ref, out, "declaration control")
        return out[out.index("AST")+1:]

    resource = '@NativeResource("release") extern type Handle; '
    first = "extern function foo(data: Array<u8, 4096>): int; "
    second = "extern function bar(h: NativeHandle<Handle>): void;"
    original = ast(resource + first + second)
    for altered in (first + second, resource + first, resource + second + first,
                    resource.replace("release", "close") + first + second,
                    resource + first.replace("4096", "16") + second,
                    resource + first.replace("data", "buf") + second,
                    resource + first.replace(": int;", ": void;") + second):
        expect_difference(original, ast(altered), "extern declaration order or contents")
    expr = "class X { f() { return new Box { a: 1, b: 2, }; } }"
    compare(ast(expr), ast(expr.replace("2,", "2")), "trailing comma")
    expect_difference(ast(expr), ast(expr.replace("b: 2,", "")), "missing initializer")
