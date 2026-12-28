"""Stage the compiler's internal parser example as a standalone test app."""
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[2]


def parser_fixture(work):
    project = work / "example"
    ignore = shutil.ignore_patterns("out", ".naxus")
    shutil.copytree(ROOT / "examples/compiler-mini/self", project, ignore=ignore)
    (project / "naxus.toml.in").rename(project / "naxus.toml")
    shutil.copytree(ROOT / "src/syntax", project / "src/syntax")
    entry = project / "src/main.nx"
    entry.write_text(entry.read_text().replace("../../../../src/syntax/", "./syntax/"))
    shutil.copytree(ROOT.parent / "tooling", work / "tooling", ignore=ignore)
    (work / "naxus.workspace.toml").write_text('[packages]\ntooling="tooling"\ncompiler-mini="example"\n')
    return project
