"""Assemble single-directory fixtures from the compiler's real sources."""


def copy_diagnostic(src, name, dest):
    source = src.parents[1] / "tooling/src/diagnostic" / name
    (dest / name).write_bytes(source.read_bytes())


def copy_graph(src, dest):
    for folder, names in (("lexer", ("token", "token-kind")), ("ast", ("node", "node-kind"))):
        for name in names:
            file = src / "syntax" / folder / (name + ".nx")
            (dest / file.name).write_bytes(file.read_bytes())
    (dest / "diagnostic.nx").write_bytes((src / "diagnostic/diagnostic.nx").read_bytes())
    (dest / "route-target.nx").write_bytes((src / "source/route-target.nx").read_bytes())
    graph = (src / "source/source-graph.nx").read_text()
    (dest / "source-graph.nx").write_text(
        graph.replace("../diagnostic/", "./").replace("../syntax/lexer/", "./").replace("../syntax/ast/", "./"))
