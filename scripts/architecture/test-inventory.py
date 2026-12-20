"""Exercise forbidden graph changes without editing a developer's checkout."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from check import check_crates, check_unit_files
from inventory import ROOT, collect, guide_links, metadata
from structure import display, select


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
            guide_links(ROOT / "rust-compiler/src/README.md", "[old link](native.rs)")

    def test_empty_role(self):
        with self.assertRaisesRegex(ValueError, "missing role"):
            guide_links(ROOT / "rust-compiler/src/README.md", "[](driver/compile.rs)")

    def test_roles_match_paths_and_guide_order(self):
        data = collect(self.graph)
        for entries in data["features"].values():
            for entry in entries:
                for key in ("implementation", "tests", "adr"):
                    self.assertEqual(len(entry[key]), len(entry["roles"][key]))
                    self.assertTrue(all(entry["roles"][key]))
        scope = select(data, "numeric", "naxus-syntax")
        self.assertEqual(len(scope["entries"]), 1)
        output = StringIO()
        with redirect_stdout(output):
            display(scope)
        self.assertIn("shift diagnostics: rust-compiler/crates/naxus-syntax/src/sem/types/binary.rs",
                      output.getvalue())
        self.assertNotIn("naxus-codegen-llvm", output.getvalue())

    def test_feature_filters_preserve_inventory(self):
        data = collect(self.graph)
        original = deepcopy(data)
        for key in ("implementation", "tests", "adr"):
            scope = select(data, "async_flow", None, key)
            self.assertEqual(len(scope["entries"]), 2)
            for entry in scope["entries"]:
                self.assertEqual(set(entry), {"package", "guide", "purpose", key, "roles"})
                self.assertEqual(list(entry["roles"]), [key])
        self.assertEqual(data, original)

    def test_cli_json_and_errors(self):
        def query(*args):
            return subprocess.run([sys.executable, "-B", str(ROOT / "scripts/architecture/structure.py"),
                                   *args], capture_output=True, text=True)

        result = query("parse_jobs", "--package", "naxus", "--adr", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        entry, = json.loads(result.stdout)["entries"]
        self.assertEqual([url.split("/")[-1][:4] for url in entry["adr"]], ["0061", "0082"])
        self.assertEqual(entry["roles"]["adr"][0], "Parallel compilation")
        self.assertNotIn("implementation", entry)
        for args in (("--tests",), ("numeric", "--package", "naxus"),
                     ("numeric", "--tests", "--implementation"), ("unknown_feature",)):
            with self.subTest(args=args):
                result = query(*args)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)

    def test_scoped_results(self):
        data = collect(self.graph)
        for key in ("async_flow", "numeric", "overload", "di", "layout", "diagnostic"):
            scope = select(data, key, None)
            consumer = "naxus" if key == "diagnostic" else "naxus-codegen-llvm"
            expected = {"naxus-syntax", consumer}
            if key == "di":
                expected.add("naxus-self")
            self.assertEqual({e["package"] for e in scope["entries"]}, expected)
        syntax, = select(data, "syntax", "naxus-self")["entries"]
        self.assertIn("naxus-compiler/src/syntax/parser/parse-session.nx", syntax["implementation"])
        self.assertIn("naxus-compiler/src/syntax/parser/parser.test.nx", syntax["tests"])
        for key in ("load", "di", "values", "ownership", "llvm", "bootstrap"):
            entry, = select(data, key, "naxus-self")["entries"]
            self.assertTrue(any(p.startswith("naxus-compiler/src/") for p in entry["implementation"]))
            self.assertTrue(any(p.startswith("scripts/bootstrap/") for p in entry["tests"]))
        for key in ("parse_jobs", "native", "runtime", "project", "test", "artifact", "load"):
            self.assertIn(key, data["features"])
        cli = select(data, None, "naxus")
        self.assertEqual(cli["specs"]["project"], "rust-compiler/tests/project.spec.rs")
        self.assertIn("rust-compiler/src/native/runtime", cli["directories"])


if __name__ == "__main__":
    unittest.main()
