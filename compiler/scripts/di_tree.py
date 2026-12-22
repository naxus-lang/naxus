"""Generate a reachable DI tree and return the last leaf path."""


def generate(root, size, steps_per_method):
    def name(i):
        return f"Service{i:05d}"

    for i in range(size):
        children = range(4 * i + 1, min(4 * i + 5, size))
        imports = "".join(f"import {{ {name(j)} }} from './service{j:05d}.nx';\n" for j in children)
        params = ", ".join(f"private s{j}: {name(j)}" for j in children)
        ctor = f"  constructor({params}) {{}}\n" if params else ""
        additions = "".join(f"    value = value + this.s{j}.run();\n" for j in children)
        steps = "".join(f"    value = value + {n}.0;\n" for n in range(1, steps_per_method + 1))
        path = root / (f"service{i:05d}.nx" if i else "main.nx")
        path.write_text(f"{imports}class {name(i) if i else 'App'} {{\n{ctor}"
                        f"  run(): double {{\n    let value = {i}.0;\n"
                        f"{additions}{steps}    return value;\n  }}\n}}\n")
    return path
