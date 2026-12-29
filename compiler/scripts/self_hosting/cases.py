"""Keep seed 1500 and its historical input set separate from new grammar cases."""
from random import Random
import re

from .compare import PROJECT


def wrap(expr):
    return "class X { f(a: int,b: int): int { return " + expr + "; } }"


def legacy(generated, baseline):
    rng = Random(1500)
    yield (PROJECT / "input.nx").read_text(), True
    methods = [("lexer", name) for name in ("mayBeKeyword", "isDigit", "isIdentifierStart",
               "isIdentifierPart", "keyword", "commentChar")]
    for file, method in methods + [("parse-session", "rightMinimum"), ("parse-session", "precedence")]:
        filename = file + ".nx"
        source = baseline[filename] if baseline else (PROJECT.parents[2] / "src/syntax" / ("lexer" if file == "lexer" else "parser") / filename).read_text()
        body = re.search(r"  " + method + r"\(.*?\n  }", source, re.S)[0]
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

    for i in range(generated):
        expr = expression(4)
        yield wrap(expr if i % 2 else expr + " +"), bool(i % 2)


def extensions():
    valid = [
        wrap("a | b ^ c & d << 2 + 1 >> 1"), wrap("[0x2A, 0b111, a[0]]"),
        wrap("sizeOf<string>()"), wrap("alignOf<string>()"), wrap("alignOf<u64>()"),
        wrap("sizeOf<Array<u8, 3>>()"), wrap("alignOf<List<string>>()"),
        wrap('offsetOf<Box<i64>>("value")'),
        wrap("a >> b > c"), wrap("a << b < c"),
        "struct Packet { data: Array<u8, 0>; }",
        "struct Nested { data: List<Array<u8, 32>>; }",
        "class A { type(Array: int) { return Array; } }",
        "extern function f(a);",
        "@A extern type X; @B extern type Y; extern function go(): void;",
        wrap("new Box { x: 1, }"),
        "import * from './all.nx'; enum E { Item(List<int>); Done; }",
        "import { X } from './x.nx'; class App { run(){ return 1; } }",
        "struct Group { items: List<List<Item>>; other: Map<string, int>; }",
        "@A @B('猫') class App { constructor(private x: X) {} @C() run() { return -2.50; } }",
        "object Counter { private n: int; inc(): void { this.n = this.n + 1; } }",
        "class A { run() { let x: List<int> = new List<int> {}; x[0] = x[1] + 1; } }",
        "class A { run() { for (let i = 0; i < 3; i = i + 1) { this.tick(i); } for (;;) {} } }",
        "class A { run() { for (i = 0;;) { i = i + 1; } } }",
        "class A { run() { match (x) { .Some(y) => { return y; } .None => { return 0; } } } }",
        "class A { run() { throw new Error { code: 1, message: '猫' }; } }",
        "class A { match(object: int) { match(object); let enum = 1; return enum; } }",
        wrap("new Box<int> { value: items[1].a }.value"),
        wrap("a = b = 1"), wrap("null"), wrap("obj.value = 1"),
    ]
    invalid = [
        "struct S { data: Array<u8>; }", "struct S { data: Array<u8, N>; }",
        "struct S { data: Array<u8, -1>; }", "struct S { data: List<1>; }",
        "struct S { data: Array<u8, 1, 2>; }",
        "extern type X; extern function go();", "@A extern type X;",
        "extern function f(a: int): int", "extern function f(); extern type X;",
        wrap("new Box { x: 1,, }"), wrap("new Box { x: , }"),
        "import {} from 'x'; class X {}",
        "import { A } 'x'; class X {}",
        "import { A } from ; class X {}",
        "enum Empty {}", "struct Empty {}", "enum E { Item }",
        "struct S { a: List<int; }", "struct S { a: ; }",
        "@X( class C {}", "object O { constructor() {} }",
        "class A { constructor(private x:) {} }",
        "object O { private x int; }",
        "class A { run(){ match (x) { .A { return 0; } } } }",
        "class A { run(){ for (let i = 0; i < 3 i = i + 1) {} } }",
        "class A { run(){ throw new Error { code: }; } }",
        wrap("a["), wrap("a[0] = "), wrap("a[0"), wrap("new List<int> {"),
        wrap("new Box { value 2 }"), wrap("2 = 1"), wrap("a = b = "), wrap("this.value = 1"),
        "// 猫𠮷\r\nclass X { f(){ let x = '猫𠮷'; a[0] = ; } }",
    ]
    for src in valid:
        yield src, True
    for src in invalid:
        yield src, False
    # Depth budget includes the method block and the expression entry.
    for n, ok in ((158, True), (159, False)):
        for expr in ("(" * n + "1" + ")" * n, "-" * n + "a", "a" + ".x" * n, "a" + "+1" * n):
            yield wrap(expr), ok
