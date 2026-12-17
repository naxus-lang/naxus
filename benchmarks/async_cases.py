"""Fixed groups. Validate every returned slot and the sum before reporting success."""


def inputs(root):
    cases = {}
    for name, width, yields in (("immediate", 2, 0), ("yield", 2, 8),
                                ("waiting", 64, 2), ("staggered", 64, 2), ("discard", 2, 1)):
        folder = root / ("async-" + name)
        folder.mkdir()
        names = [f"v{i}" for i in range(width)]
        calls = [f"this.child({i + 1})" for i in range(width)]
        body = ""
        prefix = ""
        if yields:
            body += f"for (let i=0; i<{yields}; i=i+1) {{ await Task.yield(); }} "
        if name == "staggered":
            body = "for (let i=0; i<n; i=i+1) { await Task.yield(); } "
        if name == "discard":
            prefix = "import { Failed } from './failed.nx';\n"
            (folder / "failed.nx").write_text("struct Failed { id:int; }")
            body = "let xs=new List<int>{}; xs.add(n); " + body + "return this.finish(xs[0]);"
            helper = "finish(n:int) { if(n==1){throw new Failed { id:n };} return n; }"
        else:
            body += "return n;"
            helper = ""
        checks = "".join(f"if ({x}!={i+1}) {{ return 0.0; }}\n" for i, x in enumerate(names))
        path = folder / "main.nx"
        path.write_text(prefix + f"""class App {{
          {helper}
          async child(n:int): Future<int> {{ {body} }}
          async run() {{
            let [{','.join(names)}] = await Task.all([{','.join(calls)}]);
            {checks}
            if ({'+'.join(names)}=={width*(width+1)//2}) {{ return 42.0; }}
            return 0.0;
          }}
        }}""")
        cases[folder.name] = path
    return cases
