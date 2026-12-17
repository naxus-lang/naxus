import json
import os
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory

from adapter import HERE, fingerprint, inputs
from measure import paired
from programs import EXT, expected, filename, generate, source
from languages import ALL, STANDARD, FORMATS, commands, display, mise_tools, selection, verify
from stress import cases, reference
from stress_inputs import generics, graph, graph_answer
from perf import validate
from report import compare, markdown, verdict


class Regression(unittest.TestCase):
    rules = json.loads((HERE / "thresholds.json").read_text())

    def test_absolute_floor(self):
        self.assertEqual(verdict("full_ms", [1]*11, [1.2]*11, self.rules), "OK")
        self.assertEqual(verdict("full_ms", [100]*11, [104]*11, self.rules), "WARN")
        self.assertEqual(verdict("full_ms", [100]*11, [105]*11, self.rules), "REVIEW")

    def test_noise_and_small_samples(self):
        self.assertEqual(verdict("runtime_ms", [1]*5, [1, 2, 1, 2, 2], self.rules), "RECHECK")
        self.assertEqual(verdict("runtime_ms", [1]*3, [2]*3, self.rules), "RECHECK")
        self.assertEqual(verdict("runtime_ms", [1]*11, [1.001]*11, self.rules), "REVIEW")
        self.assertEqual(verdict("full_ms", [10]*5, [11]*5, self.rules, False), "REVIEW")

    def test_allocations_and_dependencies(self):
        def side(n, names):
            return {"cases": {"bench": {"samples": {"allocations": [n]},
                                        "details": {"undefined": names}}}}
        data = dict(target=side(1, ["foo"]), baseline=side(0, []), paired=True, rules=self.rules)
        self.assertEqual([r[-1] for r in compare(data)], ["REVIEW", "REVIEW"])
        data["target"]["cases"]["bench"]["details"]["output"] = "changed"
        with self.assertRaises(ValueError):
            compare(data)

    def test_history_guard(self):
        with self.assertRaisesRegex(ValueError, "environment"):
            validate({"schema": 1, "environment": "a"}, {"schema": 1, "environment": "b"})

    def test_order_and_warmup(self):
        from types import SimpleNamespace
        a, b = SimpleNamespace(samples={}), SimpleNamespace(samples={})
        order = []
        def sample(side, i):
            order.append(side is a)
            return {"x": i}
        paired([a, b], 2, sample)
        self.assertEqual(order, [True, False, False, True]*2)
        self.assertEqual(a.samples, {"x": [2, 3]})

    def test_report(self):
        target = dict(commit="abc", binary_sha256="hash", cases={
            "bench": dict(samples={"full_ms": [2]}, details={})})
        data = dict(target=target, mode="single", id="abc", runs=1,
                    inputs={"generated": {}}, environment=dict(system="OS", cpu="CPU", clang="CC"))
        data["summary"] = compare(data)
        self.assertIn("| bench | full_ms | — | 2.000 |", markdown(data))

    def test_language_matrix(self):
        self.assertEqual(set(EXT), {"naxus", "rust", "go", "c", "cpp", "typescript", "csharp", "java"})
        self.assertEqual(set(EXT), set(FORMATS))
        self.assertEqual(display("cpp"), "C++")
        cmd, = commands("cpp", HERE, "/usr/bin/clang", None, HERE, False)
        self.assertEqual(cmd, [Path("/usr/bin/clang++"), "-std=c++23", "-O2", "main.cpp", "-o", "App"])

    def test_groups(self):
        self.assertEqual(STANDARD, ("naxus", "c", "cpp", "rust", "go"))
        self.assertEqual(ALL, STANDARD + ("typescript", "csharp", "java"))
        self.assertEqual(selection(False, None), ("standard", STANDARD))
        self.assertEqual(selection(True, None), ("all", ALL))
        self.assertEqual(selection(False, ["java"]), ("custom", ["java"]))
        self.assertEqual(mise_tools(STANDARD), ["go@1.26.12"])
        self.assertEqual(mise_tools(["java"]), ["java@graalvm-community-25.0.2"])

    def test_java_native(self):
        compile_cmd, link = commands("java", HERE, "clang", None, HERE, False)
        self.assertEqual(compile_cmd, ["javac", "-proc:none", "-d", "classes", "@sources.txt"])
        self.assertEqual(link[0], "native-image")
        self.assertIn("--no-fallback", link)
        self.assertEqual(link[-3:], ["Main", "-o", "App"])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            generate(root, "java", 7, 8, 1)
            names = (root/"sources.txt").read_text().splitlines()
            self.assertEqual(names, ["Main.java"] + [f"S{i}.java" for i in range(1,7)])
            self.assertIn("System.out.println(run())", (root/"Main.java").read_text())

    def test_tree_inputs(self):
        for lang in EXT:
            with self.subTest(lang=lang), TemporaryDirectory() as tmp:
                root = Path(tmp)
                generate(root, lang, 6, 8, 100)
                self.assertEqual(len(list(root.glob("*." + EXT[lang]))), 6)
                leaf = root / filename(lang, 5)
                self.assertNotEqual(leaf.read_text(), source(lang, 5, 6, 8, 100, 1))

    def test_checksum(self):
        self.assertEqual(expected(5, 8, 0), "190")
        self.assertEqual(expected(5, 8, 1), "6287")
        self.assertNotEqual(expected(5, 8, 100), expected(5, 8, 100, 1))

    def test_invalid_result(self):
        with self.assertRaisesRegex(RuntimeError, "expected 42"):
            verify("true", HERE, "42")

    def test_generated_fanout(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = Path(os.environ.get("NAXUS_COMPILER", HERE.parent))
            cases = inputs(repo, root, False, [10], 8, True, True)
            stats = fingerprint(root, cases)["generated"]["di-10"]
            self.assertEqual((stats["files"], stats["direct_callers"], stats["imports"]), (10, 7, 15))

    def test_stress_matrix(self):
        matrix = set(cases())
        self.assertEqual(len(matrix), 13)
        self.assertNotIn(("naxus", "derive"), matrix)
        for lang, variant in matrix:
            self.assertIn((lang, reference(variant, "full")[0]), matrix)
        self.assertEqual(reference("lto", "full"), ("many", "full"))

    def test_generic_control(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            values = set()
            for lang, name in [("rust", "main.rs"), ("naxus", "main.nx")]:
                for variant in ("reuse", "many", "lto"):
                    values.add(generics(p, lang, 4, variant))
                    code = (p/name).read_text()
                    self.assertEqual(code.count("Tag3"), 1 if variant == "reuse" else 2)
                    if variant == "many":
                        baseline = code
                    if variant == "lto":
                        self.assertEqual(code, baseline)
            self.assertEqual(len(values), 1)

    def test_graph_changes(self):
        for shape in ("fan", "chain"):
            for lang in ("cargo", "rust", "naxus"):
                with TemporaryDirectory() as tmp:
                    main, leaf = graph(Path(tmp), lang, 5, shape)
                    self.assertIn("x = 2;", main.read_text())
                    self.assertIn("x + 1", leaf.read_text())
            answers = [int(graph_answer(5, shape, s)) for s in ("full","unchanged","root","bottom")]
            self.assertEqual(answers, [36,36,40,44] if shape == "fan" else [18,18,19,20])


if __name__ == "__main__":
    unittest.main()
