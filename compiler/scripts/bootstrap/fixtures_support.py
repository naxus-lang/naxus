"""Assemble single-directory fixtures from the compiler's real sources."""
from pathlib import Path
import re
import shutil


def prepare_text_readers(app):
    """Keep the private byte readers out of installed packages."""
    bootstrap = Path(__file__).resolve().parent
    fixture = bootstrap / "fixtures/text-readers"
    package = app / "packages/@naxus/text"
    shutil.copytree(bootstrap.parents[1] / "standard/text", package)
    shutil.copyfile(fixture / "chunk-checks.nx", package / "chunk-checks.nx")
    shutil.copyfile(fixture / "main.nx", app / "main.nx")


def prepare_nested_routing(app):
    fixtures = Path(__file__).resolve().parent / "fixtures"
    shutil.copytree(fixtures / "nested-routing", app)
    for name in ("board-scope.nx", "city.nx", "naxus.toml", "pulse-state.nx", "pulse.nx",
                 "pulse-model.nx", "cache.nx", "editor.nx", "action-bar.nx", "row-base.nx",
                 "responses.nx", "response-scope.nx", "row.html", "row.nx", "search.html", "search.nx"):
        shutil.copyfile(fixtures / "component-instances" / name, app / name)


def copy_diagnostic(src, name, dest):
    source = src.parents[1] / "tooling/src/diagnostic" / name
    (dest / name).write_bytes(source.read_bytes())


def copy_graph(src, dest):
    for folder, names in (("lexer", ("token", "token-kind")), ("ast", ("node", "node-kind"))):
        for name in names:
            file = src / "syntax" / folder / (name + ".nx")
            (dest / file.name).write_bytes(file.read_bytes())
    (dest / "diagnostic.nx").write_bytes((src / "diagnostic/diagnostic.nx").read_bytes())
    graph = (src / "source/source-graph.nx").read_text()
    for name in re.findall(r"from '\./([a-z0-9-]+\.nx)';", graph):
        item = (src / "source" / name).read_text()
        (dest / name).write_text(item.replace("../syntax/lexer/", "./").replace("../syntax/ast/", "./"))
    (dest / "source-graph.nx").write_text(
        graph.replace("../diagnostic/", "./").replace("../syntax/lexer/", "./").replace("../syntax/ast/", "./"))
