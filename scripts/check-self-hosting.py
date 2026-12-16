"""Compare Naxus AOT token ranges and AST edges against naxus-syntax."""
import argparse
from pathlib import Path
from random import Random
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

mini = Path("examples/compiler-mini/self")
oracle = Path("target/debug/examples/syntax-dump").resolve()
rng = Random(1500)


def normalize(src, lines):
    if lines[0] == "lex":
        return ["lex " + lines[1]]
    ast = lines.index("AST")
    assert ast % 3 == 0
    output = [" ".join(lines[i:i+3]) for i in range(0, ast, 3)] + ["AST"]
    tokens = [(lines[i], src[int(lines[i+1]):int(lines[i+2])]) for i in range(0, ast, 3)]
    data = lines[ast+1:]
    if data[0] == "parse":
        return output + ["parse " + data[1]]
    nodes = []
    for i in range(0, len(data), 4):
        tag = data[i]
        token, left, right = map(int, data[i+1:i+4])
        assert -1 <= token < len(tokens)
        assert -1 <= left < len(nodes) and -1 <= right < len(nodes)
        nodes.append((tag, token, left, right))

    def sequence(idx):
        items = []
        while idx != -1:
            tag, _, idx, item = nodes[idx]
            assert tag == "Sequence" and item >= 0
            items.append(item)
        return items[::-1]

    def typ(idx, default="-"):
        if idx == -1:
            return default
        assert nodes[idx][0] == "Type"
        return tokens[nodes[idx][1]][1]

    def visit(idx):
        assert idx >= 0
        tag, token, l, r = nodes[idx]
        kind, text = tokens[token] if token != -1 else ("", "")
        if tag == "Class":
            output.append("class " + text)
            for method in sequence(l):
                visit(method)
        elif tag == "Method":
            output.append("method " + text)
            signature, _, params, result = nodes[l]
            assert signature == "Signature"
            for param in sequence(params):
                visit(param)
            output.append("result " + typ(result))
            visit(r)
            output.append("end")
        elif tag == "Block":
            for stmt in sequence(l):
                visit(stmt)
        elif tag == "If":
            visit(l)
            output.append("if")
            branches, _, yes, no = nodes[r]
            assert branches == "Branches"
            visit(yes)
            if no != -1:
                output.append("else")
                visit(no)
            output.append("endif")
        elif tag == "Param":
            output.append(f"param {text} {typ(l, 'double')}")
        elif tag == "Let":
            if r != -1:
                visit(r)
            output.append(f"let {text} {typ(l)} {int(r != -1)}")
        elif tag in ("Return", "Statement"):
            visit(l)
            output.append("return" if tag == "Return" else "stmt")
        elif tag == "Atom":
            if kind == "Integer":
                output.append(f"int {int(text)}")
            elif kind == "StringLiteral":
                output.append("str " + text[1:-1])
            elif kind == "Identifier":
                output.append("id " + text)
            elif kind == "This":
                output.append("this")
            else:
                assert kind in ("True", "False")
                output.append("bool " + text)
        elif tag == "Binary":
            visit(l)
            visit(r)
            output.append("bin " + text)
        elif tag == "Unary":
            visit(l)
            if text == "*":
                output.append("call #deref 1")
            if text == "-":
                if output[-1].startswith("int "):
                    output[-1] = f"int {-int(output[-1][4:])}"
                else:
                    output.append("call #neg 1")
        elif tag == "Field":
            visit(l)
            output.append("field " + text)
        elif tag in ("Call", "Invoke"):
            if tag == "Invoke":
                visit(l)
            args = sequence(r if tag == "Invoke" else l)
            for arg in args:
                visit(arg)
            output.append(f"{tag.lower()} {text} {len(args)}")
        else:
            raise AssertionError(tag)
    visit(len(nodes)-1)
    return output


def wrap(expr):
    return "class X { f(a: int,b: int): int { return " + expr + "; } }"


def cases():
    yield (mini / "input.nx").read_text(), True
    methods = [("lexer", name) for name in ("mayBeKeyword", "isDigit", "isIdentifierStart",
               "isIdentifierPart", "keyword", "commentChar")]
    for file, method in methods + [("parse-session", "rightMinimum"), ("parse-session", "precedence")]:
        body = re.search(r"  " + method + r"\(.*?\n  }", (mini / (file + ".nx")).read_text(), re.S)[0]
        yield "class X {\n" + body + "\n}", True
    yield "class X {f(){if (true) {if (false) {return 1;} else {}} else {return 0;}}}", True
    yield "class X {f(){if (true) {} else }}", False
    yield 'class X { f(a) { let b: int; this.log("猫"); let y = true; return false; } }', True
    for expr in ["1+2*3", "(1+2)*3", "10-3-2", "-1+2", "this.add(f(1,2),b).x", "a==b",
                 "a!=b", "a>=b", "a<=b", "this.x", "f()", "a //猫\r\n+ b", "'あ😀'"]:
        yield wrap(expr), True
    for op in "+ - * / % == != < > <= >=".split():
        for x in ["a", "1", "-b", "this.x"]:
            yield wrap(f"{x} {op} (a + b)"), True
    for src in ["class X {\n // 猫\n", "class X { f(x: ) {} }", "class X {f(){let x;}}",
                "class X {f(){let = 3;}}", "class X {f(){return 1", 'class X {f(){return "猫',
                "class X {f(){let x = 1 + ;}}", "class X {f(){return 1;}\n//猫", "//😀\n☃"]:
        yield src, False
    for expr in ["", "1 +", "(a", "f(a,)", "this.", "a b", "a + ☃", '"猫\n', "f((b)", "a + )", "1 + * b", "1 + *"]:
        for prefix in ["", "// 日本語\n", "// 結合é😀\r\n", "\n\t"]:
            yield prefix + wrap(expr), expr == "1 + * b"

    def expression(depth):
        if not depth or rng.randrange(4) == 0:
            return rng.choice(["a", "b", "this.x", str(rng.randrange(500))])
        a, b = expression(depth-1), expression(depth-1)
        return rng.choice([f"({a})", f"this.f({a},{b})", f"-({b})", f"{a} {rng.choice('+-*/%')} {b}"])

    for i in range(args.generated):
        expr = expression(4)
        yield wrap(expr if i % 2 else expr + " +"), bool(i % 2)


parser = argparse.ArgumentParser()
parser.add_argument("--generated", type=int, default=0)
args = parser.parse_args()
with TemporaryDirectory() as tmp:
    base = Path(tmp)
    ir, exe = base / "self.ll", base / "self"
    subprocess.run(["target/debug/naxus", "compile", mini / "main.nx", "-o", ir], check=True)
    subprocess.run(["llvm-as", ir, "-o", "/dev/null"], check=True)
    ir.write_text(ir.read_text().replace("@malloc(", "@tracked_malloc(").replace("@free(", "@tracked_free("))
    subprocess.run([*(["xcrun", "clang", "-liconv"] if sys.platform == "darwin" else ["clang"]),
                    "-O2", "-Wno-override-module", "-fsanitize=address", "-include", "scripts/track-alloc.h", ir, "scripts/track-alloc.c",
                    *[f"runtime/naxus_{name}.c" for name in ["rt", "io", "map", "list", "json"]],
                    "-o", exe], check=True)
    counts = [0, 0]
    for i, (src, valid) in enumerate(cases()):
        (base / "input.nx").write_bytes(src.encode())
        ref = subprocess.check_output([oracle], cwd=base, text=True, timeout=5).splitlines()
        p = subprocess.run([exe], cwd=base, capture_output=True, text=True, timeout=5)
        assert p.returncode == int(not valid) and p.stderr == "live=0\n", (i, src, p)
        actual = normalize(src, p.stdout.splitlines())
        assert actual == ref, (i, src, actual, ref)
        if src == wrap("1+2*3"):
            assert actual[-7:] == ["int 1", "int 2", "int 3", "bin *", "bin +", "return", "end"]
        counts[valid] += 1
    print(f"seed=1500 valid={counts[1]} invalid={counts[0]} matched")
