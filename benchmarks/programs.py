"""Equivalent 4-ary trees. Each node lives in its own source file."""
from pathlib import Path
import json
import shutil

EXT = dict(naxus="nx", rust="rs", go="go", c="c", cpp="cpp", typescript="ts", csharp="cs", java="java")


def expected(size, steps, rounds, delta=0):
    value = size * (size-1)//2 + size * steps * (steps+1)//2 + delta
    for _ in range(rounds):
        value = (value * 33 + 17) & 2147483647
    return str(value)


def filename(lang, i):
    if lang == "java":
        return "Main.java" if not i else f"S{i}.java"
    return ("main" if not i else f"service{i:05d}") + "." + EXT[lang]


def source(lang, i, size, steps, rounds, delta=0):
    kids = range(4*i+1, min(size, 4*i+5))
    seed = i + delta
    head = ""
    tail = ""
    start = f"let value = {seed};"
    child = "f{}()"
    if lang == "naxus":
        head = "".join(f"import {{ Service{j:05d} }} from './{filename(lang,j)}';\n" for j in kids)
        head += "class " + (f"Service{i:05d}" if i else "App") + " {\n"
        if kids:
            args = ", ".join(f"private s{j}: Service{j:05d}" for j in kids)
            head += f"  constructor({args}) {{}}\n"
        head += "  run(): int {\n" if i else "  run() {\n"
        child = "this.s{}.run()"
        tail = "}\n"
    elif lang == "rust":
        head = "".join(f'include!("{filename(lang,j)}");\n' for j in kids)
        head += f"fn f{i}() -> i64 {{\n"
        start = f"let mut value: i64 = {seed};"
    elif lang in ("c", "cpp"):
        header = "cstdio" if lang == "cpp" else "stdio.h"
        head = f"#include <{header}>\n" if not i else ""
        head += "".join(f'#include "{filename(lang,j)}"\n' for j in kids)
        head += f"static long long f{i}(void) {{\n"
        start = f"long long value = {seed};"
    elif lang == "go":
        head = "package main\n" + ('import "fmt"\n' if not i else "")
        head += f"func f{i}() int64 {{\n"
        start = f"var value int64 = {seed};"
    elif lang == "typescript":
        head = f"function f{i}(): number {{\n"
    elif lang == "java":
        name = f"S{i}" if i else "Main"
        head = f"public final class {name} {{\n  static long run() {{\n"
        start = f"long value = {seed}L;"
        child = "S{}.run()"
        tail = "}\n"
    elif lang == "csharp":
        head = f"static class S{i} {{\n  public static long Run() {{\n"
        start = f"long value = {seed};"
        child = "S{}.Run()"
        tail = "}\n"
    body = [start] + ["value = value + " + child.format(j) + ";" for j in kids]
    body += [f"value = value + {n};" for n in range(1, steps+1)]
    if not i:
        if rounds:
            loop = {"rust": f"for _ in 0..{rounds} {{",
                    "go": f"for k := 0; k < {rounds}; k++ {{"}.get(lang)
            if not loop:
                decl = "int" if lang in ("c", "cpp", "csharp", "java") else "let"
                loop = f"for ({decl} k = 0; k < {rounds}; k = k + 1) {{"
            body += [loop, "  value = (value * 33 + 17) & 2147483647;", "}"]
        tail = {
            "naxus": "}\n",
            "rust": 'fn main() { println!("{}", f0()); }\n',
            "c": 'int main(void) { printf("%lld\\n", f0()); return 0; }\n',
            "cpp": 'int main() { std::printf("%lld\\n", f0()); return 0; }\n',
            "go": 'func main() { fmt.Println(f0()) }\n',
            "typescript": 'console.log(f0());\n',
            "java": '  public static void main(String[] args) { System.out.println(run()); }\n}\n',
            "csharp": '  static void Main() { System.Console.WriteLine(Run()); }\n}\n',
        }[lang]
    body += ["console.log(value);", "return 0.0;"] if not i and lang == "naxus" else ["return value;"]
    return head + "".join(f"    {line}\n" for line in body) + "}\n" + tail


def generate(root, lang, size, steps, rounds):
    for i in range(size):
        (root / filename(lang, i)).write_text(source(lang, i, size, steps, rounds))
    if lang == "java":
        # Avoid the OS argument-length limit on large projects.
        (root / "sources.txt").write_text("".join(filename(lang, i) + "\n" for i in range(size)))
    if lang == "typescript":
        (root / "tsconfig.json").write_text(json.dumps({"compilerOptions": {
            "target": "ES2022", "module": "none", "outFile": "app.js", "strict": True,
            "noEmitOnError": True, "skipLibCheck": True, "types": []}}))
        (root / "sea.json").write_text(json.dumps({
            "main": "app.js", "output": "App", "disableExperimentalSEAWarning": True}))
    if lang == "csharp":
        shutil.copy(Path(__file__).with_name("App.csproj"), root)
    if lang == "go":
        # A fresh module identity keeps the Go standard-library cache warm without
        # reusing the application package between full builds.
        (root / "go.mod").write_text(f"module example.org/{root.name}\n\ngo 1.26\n")
