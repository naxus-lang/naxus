"""Cross-check emitted storage using LLVM GEP, independently of the Naxus queries."""
from pathlib import Path
from subprocess import check_output, run
from tempfile import TemporaryDirectory
import sys

from split_build import clang_path
compiler = Path("target/debug/naxus").resolve()
legacy = "--baseline" in sys.argv
if legacy:
    compiler = Path(sys.argv[sys.argv.index("--baseline")+1]).resolve()
with TemporaryDirectory() as temp:
    root = Path(temp)
    def decl(name, fields, imports=""):
        (root/f"{name.lower()}.nx").write_text(f"{imports}struct {name} {{ {fields} }}\n")
    def use(name):
        return f"import {{ {name} }} from './{name.lower()}.nx';\n"
    decl("Inner", "value: u64; flag: u8;")
    decl("Outer", "inner: Inner; tail: u8;", use("Inner"))
    decl("Zero", "items: Array<u8, 0>;")
    decl("Wide", "a: u8; b: u64; c: u8;")
    decl("Compact", "b: u64; a: u8; c: u8;")
    names = ["Inner", "Outer", "Zero", "Wide", "Compact"]
    main = root/"main.nx"
    ir = root/"test.ll"
    main.write_text("".join(map(use, names)) + "class App { run() { return 0.0; } }")
    run([compiler, "compile", main, "-o", ir], check=True)
    types = [line for line in ir.read_text().splitlines() if line.startswith("%") and
             line.split()[0][1:] in names]
    def gep(ty, indices):
        return f"ptrtoint (ptr getelementptr ({ty}, ptr null, {indices}) to i64)"
    values = [gep("%"+name, "i32 1") for name in names]
    values.append(gep("%Outer", "i32 0, i32 " + ("2" if legacy else "1")))
    types += [f"@v{i} = constant i64 {e}" for i, e in enumerate(values)]
    probe = root/"probe.ll"
    probe.write_text("\n".join(types)+"\n")
    c = root/"probe.c"
    c.write_text('#include <stdio.h>\nint main(void){\n' + "".join(
        f'extern const long long v{i}; printf("%lld ",v{i});\n' for i in range(len(values)))+"}\n")
    run([clang_path(), "-Wno-override-module", probe, c, "-o", root/"probe"], check=True)
    actual = list(map(int, check_output([root/"probe"]).split()))
    print("Inner Outer Zero Wide Compact Outer.tail", actual)
    assert actual == ([16,16,0,24,16,9] if legacy else [16,24,1,24,16,16])
    if legacy:
        sys.exit(0)

    # The same shape as the I686/LP64 unit test. No target SDK or link required.
    for target, size, align, offsets in [
        ("i686-unknown-linux-gnu", 20, 4, [0, 4, 12, 16]),
        ("x86_64-unknown-linux-gnu", 32, 8, [0, 8, 16, 24]),
        ("aarch64-unknown-linux-gnu", 32, 8, [0, 8, 16, 24]),
    ]:
        code = "typedef struct { unsigned char a; long long n; void *text; unsigned char present, flag; } Row;\n"
        code += f'_Static_assert(sizeof(Row)=={size} && _Alignof(Row)=={align}, "shape");\n'
        for field, offset in zip(["a", "n", "text", "present"], offsets):
            code += f'_Static_assert(__builtin_offsetof(Row,{field})=={offset}, "{field}");\n'
        run(["clang", "-target", target, "-x", "c", "-fsyntax-only", "-"],
            input=code, text=True, check=True)

    # The sample exercises constant folding, specialization, aligned List growth,
    # nested reads and the formerly zero-sized row.
    run([compiler, "compile", "examples/layout/main.nx", "-o", ir], check=True)
    for opt in ["-O0", "-O2"]:
        run([clang_path(), "-Wno-override-module", opt, "-fsanitize=address,undefined",
             ir, *[f"runtime/naxus_{s}.c" for s in ("rt", "list", "map", "json")],
             "-o", root/"sample"], check=True)
        assert check_output([root/"sample"]).split() == b"48 16 16 32 12 32 16 16 19 3 1".split()

    # Independently compare the Naxus table, the actual LLVM types and C.
    from random import Random
    from shutil import copyfile
    rng = Random(16)
    for attr in ("repr", "align"):
        copyfile(f"packages/@naxus/memory/{attr}.nx", root/f"{attr}.nx")
    c_types = {"u8":"unsigned char", "u32":"unsigned int", "u64":"unsigned long long",
               "i32":"int", "int":"long long", "f32":"float", "double":"double"}
    # Independent heap allocations and copies of nested, nullable JSON and enum data.
    decl("Detail", "age?: int; name: string;", use("Align")+"@Align(16)\n")
    decl("Item", "id: int; detail: Detail; other?: Detail; title: string;", use("Detail"))
    (root/"choice.nx").write_text(use("Detail")+"enum Choice { Empty; Some(Detail); }")
    main.write_text(use("Item")+use("Choice")+"""
class App {
  run() {
    let rows = Json.decode<List<Item>>('[{"id":1,"detail":{"age":42,"name":"ok"},"other":{"name":"second"},"title":"end"}]');
    if (Json.peekDecodeOk() == false) { return 1.0; }
    let first = rows[0];
    let detail = first.detail;
    let choice = Choice.Some(detail);
    match (choice) {
      .Some(item) => { console.log(item.name); }
      .Empty => { return 2.0; }
    }
    console.log(first.title);
    console.log(sizeOf<Choice>());
    console.log(alignOf<Choice>());
    console.log(offsetOf<Item>("other"));
    console.log(offsetOf<Item>("title"));
    let bad = Json.decode<List<Item>>('[{"id":1,"detail":{"name":"ok"},"other":{"name":1}}]');
    if (Json.peekDecodeOk()) { return 3.0; }
    return 0.0;
  }
}
""")
    run([compiler, "compile", main, "-o", ir], check=True)
    text = ir.read_text()
    assert "call ptr @aligned_alloc(i64 16" in text
    ir.write_text(text.replace("@malloc(", "@tracked_malloc(")
                      .replace("@aligned_alloc(", "@tracked_aligned_alloc(")
                      .replace("@free(", "@tracked_free("))
    run([clang_path(), "-O2", "-Wno-override-module", "-fsanitize=address,undefined",
         "-include", "scripts/track-alloc.h", ir, "scripts/track-alloc.c",
         *[f"runtime/naxus_{s}.c" for s in ("rt", "list", "map", "json")],
         "-o", root/"owned"], check=True)
    result = run([root/"owned"], capture_output=True)
    assert (result.returncode, result.stdout.split(), result.stderr.strip()) == (
        0, b"ok end 48 16 48 96".split(), b"live=0"), result

    count = 1000 if "--generated" in sys.argv else 24
    imports = []
    layouts = {}
    declarations = ["#include <stddef.h>"]
    for i in range(count):
        name = f"Case{i}"
        attrs = use("Repr")
        prefix = '@Repr("C")\n'
        over = i % 5 == 0
        if over:
            attrs += use("Align")
            boundary = (16, 32, 64)[(i // 5) % 3]
            prefix += f"@Align({boundary})\n"
        fields = []
        c_fields = []
        for j in range(rng.randint(1, 8)):
            ty = rng.choice(list(c_types))
            c_ty = c_types[ty]
            suffix = ""
            if i and i % 3 == 1 and j == 0:
                ty = c_ty = f"Case{i-1}"
                attrs += use(ty)
            elif rng.randrange(4) == 0:
                n = rng.randint(1, 17)
                suffix = f"[{n}]"
                ty = f"Array<{ty}, {n}>"
            fields.append(f"f{j}: {ty};")
            c_fields.append(f"{c_ty} f{j}{suffix};")
        decl(name, " ".join(fields), attrs+prefix)
        imports.append(use(name))
        align = f"__attribute__((aligned({boundary})))" if over else ""
        declarations.append("typedef struct "+align+" { "+" ".join(c_fields)+" } "+name+";")
        layouts[name] = len(fields)
    main.write_text("".join(imports)+"class App { run() { return 0.0; } }")
    table = {}
    for line in check_output([compiler, "layout", main], text=True).splitlines():
        if line.startswith("  "):
            table[key].append(int(line.split()[-1]))
        else:
            key, size, align, stride = line.split()
            table[key] = [int(x.split("=")[1]) for x in (size, align)]
            assert stride == f"stride={table[key][0]}"
    run([compiler, "compile", main, "-o", ir], check=True)
    types = [line for line in ir.read_text().splitlines()
             if line.startswith(("target ", "%Case"))]
    checks = []
    constants = []
    for name, length in layouts.items():
        exprs = [gep("%"+name, "i32 1"), gep("{ i8, %"+name+" }", "i32 0, i32 1")]
        exprs += [gep("%"+name, f"i32 0, i32 {i}") for i in range(length)]
        c_exprs = [f"sizeof({name})", f"_Alignof({name})"] + [
            f"offsetof({name},f{i})" for i in range(length)]
        assert len(table[name]) == len(exprs)
        for value, expr, c_expr in zip(table[name], exprs, c_exprs):
            constants.append("  i64 "+expr)
            declarations.append(f'_Static_assert({c_expr} == {value}, "{c_expr}");')
            checks.append(value)
    probe.write_text("\n".join(types)+f"\n@actual = constant [{len(checks)} x i64] [\n"+
                     ",\n".join(constants)+"\n]\n")
    c.write_text("\n".join(declarations)+"""
extern const long long actual[];
const long long expected[] = {""" + ",".join(map(str,checks)) + """};
int main(void) {
    for (size_t i=0; i<sizeof(expected)/sizeof(*expected); ++i)
        if (actual[i] != expected[i]) return 1;
    return 0;
}
""")
    run([clang_path(), "-Wno-override-module", probe, c, "-o", root/"compare"], check=True)
    run([root/"compare"], check=True)
    print(f"{count} layouts, {len(checks)} sizes/alignments/offsets passed (Naxus, LLVM, C)")
