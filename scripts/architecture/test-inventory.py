"""Exercise forbidden graph changes without editing a developer's checkout."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from check import check_crates, check_unit_files
from inventory import ROOT, collect, guide_links, metadata
from structure import select


class StructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = metadata()

    def test_missing_spec(self):
        graph = deepcopy(self.graph)
        package = next(p for p in graph["packages"] if p["name"] == "naxus")
        package["targets"] = [t for t in package["targets"] if "test" not in t["kind"]]
        with self.assertRaisesRegex(SystemExit, "registrations"):
            check_crates(graph)

    def test_reverse_edge(self):
        graph = deepcopy(self.graph)
        keys = {p["name"]: p["id"] for p in graph["packages"]}
        syntax = next(n for n in graph["resolve"]["nodes"] if n["id"] == keys["naxus-syntax"])
        syntax["dependencies"].append(keys["naxus-codegen-llvm"])
        with self.assertRaisesRegex(SystemExit, "forbidden dependency"):
            check_crates(graph)

    def test_orphan_unit(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "orphan.test.rs").touch()
            with self.assertRaisesRegex(SystemExit, "unit test modules"):
                check_unit_files(Path(tmp))

    def test_stale_reference(self):
        with self.assertRaisesRegex(ValueError, "missing native.rs"):
            guide_links(ROOT / "src/README.md", "[old link](native.rs)")

    def test_scoped_results(self):
        data = collect(self.graph)
        for key in ("async_flow", "numeric", "overload", "di", "layout", "diagnostic"):
            scope = select(data, key, None)
            consumer = "naxus" if key == "diagnostic" else "naxus-codegen-llvm"
            self.assertEqual({e["package"] for e in scope["entries"]},
                             {"naxus-syntax", consumer})
        for key in ("parse_jobs", "native", "runtime", "project", "test", "artifact", "load"):
            self.assertIn(key, data["features"])
        cli = select(data, None, "naxus")
        self.assertEqual(cli["specs"]["project"], "spec/project.spec.rs")
        self.assertIn("src/native/runtime", cli["directories"])


if __name__ == "__main__":
    unittest.main()
