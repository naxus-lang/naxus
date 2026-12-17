"""Equivalent computations. Generate all files before the build clock starts."""


def generics(root, lang, count, variant):
    # Same types, same number of calls, same work. Only vary the type argument.
    nx = lang == "naxus"
    header, calls = [], []
    answer = 1
    for i in range(count):
        tag = f"Tag{i}"
        if nx:
            (root/f"tag{i}.nx").write_text(f"struct {tag} {{ id: int; }}\n")
            header.append(f"import {{ {tag} }} from './tag{i}.nx';")
        else:
            derive = "#[derive(Debug,Clone,Copy,PartialEq,Eq,Hash)]" if variant == "derive" else ""
            header.append(f"{derive} struct {tag} {{ id: i64 }}")
        ty = "Tag0" if variant == "reuse" else tag
        if nx:
            calls.append(f"x = this.mix(new {ty} {{ id: {i} }}, x);")
        else:
            calls.append(f"x = mix({ty} {{ id: {i} }}, x);")
        answer += 8
        for step in range(8):
            answer = (answer * 33 + step) & 2147483647
    body = "\n".join(f"v = (v * 33 + {i}) & 2147483647;" for i in range(8))
    if nx:
        code = ("class App { mix<T>(tag: T, x: int): int { let v = x + sizeOf<T>();\n" + body +
                "\nreturn v; } run() { let x = 1;\n" + "\n".join(calls) +
                "\nconsole.log(x); return 0.0; } }\n")
    else:
        code = ("fn mix<T>(_tag:T, x:i64)->i64 { let mut v = x + std::mem::size_of::<T>() as i64;\n" +
                body + '\nv } fn main() { let mut x = 1;\n' + "\n".join(calls) +
                '\nprintln!("{}", x); }\n')
    (root/("main.nx" if nx else "main.rs")).write_text("\n".join(header)+"\n"+code)
    return str(answer)


def manifest(root, name, deps, binary=False):
    target = '[[bin]]\nname="app"\npath="main.rs"\n' if binary else '[lib]\npath="lib.rs"\n'
    paths = "".join(f'n{i}={{path="{"" if binary else "../"}n{i}"}}\n' for i in deps)
    (root/"Cargo.toml").write_text(
        f'[package]\nname="{name}"\nversion="0.1.0"\nedition="2024"\n' +
        target + '[dependencies]\n' + paths +
        ('[profile.release]\nopt-level=2\nincremental=true\n' if binary else ''))


def graph(root, lang, count, shape):
    """Root + count providers. n0 is the bottom dependency in both shapes."""
    nx = lang == "naxus"
    cargo = lang == "cargo"
    for i in range(count+1):
        app = i == count
        deps = ([] if not i else list(range(1, count)) if app and shape == "fan" else
                [0] if shape == "fan" else [i-1])
        if nx:
            header = "".join(f"import {{ Node{j} }} from './node{j}.nx';\n" for j in deps)
            params = ", ".join(f"private n{j}: Node{j}" for j in deps)
            ctor = f"constructor({params}) {{}}\n" if deps else ""
            expr = " + ".join(f"this.n{j}.calc(x)" for j in deps) or "x + 1"
            method = ("run() { let x = 2; console.log(" + expr + "); return 0.0; }" if app
                      else "calc(x: int): int { return " + expr + " + 3; }")
            name = "App" if app else f"Node{i}"
            (root/("main.nx" if app else f"node{i}.nx")).write_text(
                header + "class " + name + " {\n" + ctor + method + "\n}\n")
        else:
            folder = root/f"n{i}" if cargo and not app else root
            folder.mkdir(exist_ok=True)
            if cargo:
                manifest(folder, "app" if app else f"n{i}", deps, app)
            prefix = "" if cargo else "crate::"
            expr = " + ".join(f"{prefix}n{j}::calc(x)" for j in deps) or "x + 1"
            if app:
                mods = "" if cargo else "".join(f"mod n{j};\n" for j in range(count))
                (root/"main.rs").write_text(mods+'fn main() { let x = 2; println!("{}", '+expr+'); }\n')
            else:
                (folder/("lib.rs" if cargo else f"n{i}.rs")).write_text(
                    "pub fn calc(x:i64)->i64 { " + expr + " + 3 }\n")
    bottom = {"cargo": "n0/lib.rs", "rust": "n0.rs", "naxus": "node0.nx"}[lang]
    return root/("main.nx" if nx else "main.rs"), root/bottom


def graph_answer(count, shape, phase):
    value = 2 + 1 + int(phase in ("root", "bottom")) + int(phase == "bottom")
    return str((value + 6)*(count-1) if shape == "fan" else value + 3*count)
