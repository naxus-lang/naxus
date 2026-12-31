"""Keep the differential survey from silently counting incomplete tests as matches."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from subprocess import CompletedProcess

from scripts.compatibility import compat
from scripts.compatibility.compat import compare, diagnostics, measure, regression


class Compatibility(unittest.TestCase):
    def test_early_references_preserve_each_profile_and_failures(self):
        args = "compiler/self", Path("input"), Path("out"), Path("stages")
        first = [{"accepted": False, "diagnostics": [compat.WORKSPACE["compiler/self"]]}, {"accepted": True}]
        late = [{"accepted": True}, {"error": "invalid-ir"}]
        with patch.object(compat, "measure", side_effect=first + late):
            serial = compat.survey(*args)
        with patch.object(compat, "measure", side_effect=first + late) as probe:
            prepared = compat.survey(*args, prepare=True)
            self.assertEqual(list(prepared), ["rust", "stage1"])
            self.assertEqual(compat.survey(*args, prepared=prepared), serial)
            self.assertEqual([c.args[1] for c in probe.call_args_list], ["rust", "stage1", "debug", "release"])
            with self.assertRaises(ValueError):
                compat.survey(*args, prepared={"stage1": first[1]})
        self.assertEqual(serial["status"]["release"], "invalid-ir")

    def test_early_references_verify_inputs_and_contents(self):
        with TemporaryDirectory() as tmp, patch.object(compat, "compiler", return_value=Path(__file__)):
            stages = Path(tmp)
            entry = stages / "input"
            entry.write_text("test")
            entries = [("probe", entry)]
            rows = {"probe": {"rust": {"accepted": True}}}
            data = {"inputs": compat.reference_inputs(entries, stages), "references": rows}
            report = stages / "references.json"
            report.write_text(compat.json.dumps(data))
            digest = compat.sha256(report.read_bytes()).hexdigest()
            self.assertEqual(compat.read_references(report, digest, entries, stages), rows)
            for invalid in ([], entries * 2):
                with self.assertRaises(ValueError):
                    compat.read_references(report, digest, invalid, stages)
            entry.write_text("changed")
            with self.assertRaises(ValueError):
                compat.read_references(report, digest, entries, stages)
            report.write_text("{}")
            with self.assertRaisesRegex(ValueError, "failed verification"):
                compat.read_references(report, digest, entries, stages)

    def test_parallel_js_fixtures_publish_one_complete_driver_per_generation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            start = Barrier(2, timeout=10)
            builds = []

            def build(binary, sdk, work, release):
                builds.append(binary)
                target = work / "probe/naxus"
                target.parent.mkdir(parents=True)
                target.write_text("partial")
                if len(builds) == 1:
                    raise RuntimeError("failed build")
                target.write_text(str(binary))
                return target

            def check(name, entry, out, stages):
                start.wait()
                return [compat.js_driver(root, p, stages, root).read_text()
                        for p in ("stage1", "debug", "release")]

            with patch.object(compat.runpy, "run_path", return_value={"driver": build}):
                with self.assertRaisesRegex(RuntimeError, "failed build"):
                    compat.js_driver(root, "stage1", root, root)
                self.assertFalse((root / "comparison-stage1").exists())
                with patch.object(compat, "survey", side_effect=check):
                    rows = compat.survey_cases([("first", root), ("second", root)], root, 2)
            expected = [compat.compiler(p, root) for p in ("stage1", "debug", "release")]
            self.assertEqual(builds, [expected[0], *expected])
            self.assertEqual(rows["first"], list(map(str, expected)))
            self.assertEqual(rows["first"], rows["second"])

    def test_parallel_cases_share_no_output_and_preserve_report_order(self):
        entries = [(name, Path(name)) for name in ("one", "two", "three", "four")]
        rendezvous = Barrier(2, timeout=10)

        def probe(name, entry, out, stages):
            (out / "input").write_text(name)
            if stages == "parallel":
                rendezvous.wait()
            self.assertEqual((out / "input").read_text(), name)
            return str(entry)

        with patch.object(compat, "survey", side_effect=probe):
            serial = compat.survey_cases(iter(entries), None, 1)
            parallel = compat.survey_cases(iter(entries), "parallel", 2)
        self.assertEqual(list(serial.items()), list(parallel.items()))
        self.assertEqual(list(parallel), [name for name, _ in entries])
        with patch.object(compat, "survey", side_effect=AssertionError("mismatch")):
            with self.assertRaisesRegex(AssertionError, "mismatch"):
                compat.survey_cases(entries, None, 2)

    def test_desktop_edit_requires_complete_inputs_and_verified_ir(self):
        name = "fixtures/desktop-edit"
        with TemporaryDirectory() as tmp:
            entry = next(p for key, p in compat.cases(Path(tmp)) if key == name)
            for unit in ("naxus.toml", "transfer.nx"):
                self.assertEqual((entry.parent / unit).read_bytes(),
                                 (compat.ROOT / "examples/text-editor" / unit).read_bytes())
            legacy = {"accepted": False, "diagnostics": ["$DIR/note-component.nx", "10", "7", "("]}
            valid = {"accepted": True}
            with patch.object(compat, "measure", side_effect=[legacy, valid, valid, valid]):
                result = compat.survey(name, entry, Path(tmp), Path(tmp))
            self.assertEqual(result["reference"], "stage1")
            self.assertEqual(result["status"], {"debug": "compile-match", "release": "compile-match"})
            with patch.object(compat, "measure", return_value=valid):
                with self.assertRaisesRegex(AssertionError, "unexpected Rust result"):
                    compat.survey(name, entry, Path(tmp), Path(tmp))
            for state in ("invalid-ir", "diagnostic-diff", "reject-match", "over-reject"):
                self.assertTrue(regression(name, state))

    def test_text_readers_use_the_same_private_package(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "fixtures/text-readers"
            compat.prepare_text_readers(app)
            package = app / "packages/@naxus/text"
            fixture = compat.ROOT / "scripts/bootstrap/fixtures/text-readers"
            self.assertEqual((app / "main.nx").read_bytes(), (fixture / "main.nx").read_bytes())
            self.assertEqual((package / "chunk-checks.nx").read_bytes(), (fixture / "chunk-checks.nx").read_bytes())
            for name in ("string-search.nx", "string-positions.nx", "string-scalar.nx", "text-ffi.nx"):
                self.assertEqual((package / name).read_bytes(), (compat.ROOT / "standard/text" / name).read_bytes())
            for profile in ("rust", "stage1", "debug", "release"):
                with patch.object(compat, "run", return_value=CompletedProcess([], 1, b"", b"bad source")) as run:
                    measure(app / "main.nx", profile, root / profile, root / "stages")
                    command = run.call_args.args[0]
                    self.assertEqual(command[2], app / "main.nx")
                    self.assertEqual(command[3], "-o" if profile == "rust" else app / "packages")
            self.assertTrue(regression("fixtures/text-readers", "reject-match"))
            self.assertTrue(regression("fixtures/text-readers", "diagnostic-diff"))
            self.assertTrue(regression("fixtures/text-readers", "invalid-ir"))

    def test_direction_and_status(self):
        accepted = {"accepted": True}
        rejected = {"accepted": False, "diagnostics": ["bad type"]}
        self.assertEqual(compare(rejected, accepted), "false-accept")
        self.assertEqual(compare(accepted, rejected), "over-reject")
        self.assertEqual(compare(accepted, accepted), "compile-match")
        self.assertEqual(compare(rejected, rejected), "reject-match")
        self.assertEqual(compare({"error": "timeout"}, accepted), "reference-error")
        self.assertEqual(compare(accepted, {"error": "invalid-ir"}), "invalid-ir")

    def test_order_location_and_text(self):
        entry = Path("/tmp/example/main.nx")
        rust = diagnostics(b"/tmp/example/main.nx:2:4 !> a\n/tmp/example/main.nx:3:5 !> b\n", entry)
        nx = diagnostics(b"/tmp/example/main.nx\n2\n4\na\n/tmp/example/main.nx\n3\n5\nb\n", entry)
        self.assertEqual(rust, nx)
        ref = {"accepted": False, "diagnostics": rust}
        for changed in (nx[4:] + nx[:4], nx[:-1], [*nx[:2], "6", *nx[3:]], [*nx[:-1], "c"]):
            self.assertEqual(compare(ref, dict(ref, diagnostics=changed)), "diagnostic-diff")

    def test_observable_effects(self):
        run = dict(exit=0, stdout="", stderr="", files={"a": "00"})
        ref = {"accepted": True, "runtime": run}
        self.assertEqual(compare(ref, ref), "run-match")
        for key, value in dict(exit=1, stdout="ff", stderr="ff", files={}).items():
            actual = dict(ref, runtime={**run, key: value})
            self.assertEqual(compare(ref, actual), "runtime-diff")

    def test_missing_output_is_not_a_rejection(self):
        with TemporaryDirectory() as tmp:
            for code in (0, 1, -6):
                with patch("scripts.compatibility.compat.run", return_value=CompletedProcess([], code, b"", b"")):
                    result = measure(Path(tmp) / "main.nx", "debug", Path(tmp) / str(code))
                    self.assertEqual(result["error"], "compiler")

    def test_rejection_with_generated_ir_is_a_compiler_error(self):
        with TemporaryDirectory() as tmp:
            main = Path(tmp) / "main.nx"

            def emit_on_error(args):
                args[-1].write_text("unexpected output")
                message = f"{main}\n1\n35\ninteger literal out of range for int\n"
                return CompletedProcess(args, 1, message.encode(), b"")

            with patch.object(compat, "run", side_effect=emit_on_error):
                result = measure(main, "debug", Path(tmp) / "debug")
            self.assertEqual(result["error"], "compiler")

    def test_application_regression(self):
        self.assertTrue(regression("examples/web-pg/main.nx", "over-reject"))
        self.assertFalse(regression("examples/web-pg/main.nx", "compile-match"))

    def test_integer_rejection_is_checked_independently_of_rust(self):
        name = "numeric/overflow"
        self.assertEqual(compat.PROBES[name], "return double(9223372036854775808);")
        accepted = {"accepted": True}
        diagnostic = ["$DIR/main.nx", "1", "35", "integer literal out of range for int"]
        rejected = {"accepted": False, "diagnostics": diagnostic}

        def probe(rust, debug, release):
            with patch.object(compat, "measure", side_effect=[rust, debug, release]):
                return compat.survey(name, Path("main.nx"), Path("out"))

        row = probe(accepted, rejected, rejected)
        self.assertEqual(row["rust_status"], {"debug": "over-reject", "release": "over-reject"})
        self.assertEqual(row["status"], {"debug": "reject-match", "release": "reject-match"})
        self.assertNotEqual(row["reference"], "rust")  # --strict must still fail.
        self.assertFalse(regression(name, "reject-match"))
        self.assertTrue(regression(name, "over-reject"))
        for bad in [accepted, {"error": "invalid-ir"}, {"error": "compiler"}, {"error": "timeout"},
                    dict(rejected, diagnostics=[]), dict(rejected, diagnostics=diagnostic + ["extra"]),
                    *(dict(rejected, diagnostics=diagnostic[:i] + [value] + diagnostic[i+1:])
                      for i, value in enumerate(["other.nx", "2", "36", "unsupported integer literal"]))]:
            with self.subTest(bad=bad):
                self.assertTrue(regression(name, probe(accepted, bad, rejected)["status"]["debug"]))
                self.assertTrue(regression(name, probe(accepted, rejected, bad)["status"]["release"]))
        self.assertTrue(regression(name, probe(rejected, rejected, rejected)["status"]["debug"]))

    def test_int_alias_requires_both_the_original_diagnostic_and_converted_execution(self):
        legacy = {"exit": 255, "stdout": "", "stderr": "", "files": {}}
        diagnostic = ["$DIR/main.nx", "8", "5", "class App.run(): 型注釈 i64 と式の型 int が一致しません"]
        rejected = {"accepted": False, "diagnostics": diagnostic}

        def probe(runtime, debug, release):
            with patch.object(compat, "measure", side_effect=[{"accepted": True}, debug, release]), \
                    patch.object(compat, "execute", return_value=runtime):
                return compat.survey("spec/primitives/4", Path("main.nx"), Path("out"))

        row = probe(legacy, rejected, rejected)
        self.assertEqual(row["rust_status"], {"debug": "over-reject", "release": "over-reject"})
        self.assertEqual(row["status"], {"debug": "reject-match", "release": "reject-match"})
        for bad in ({"accepted": True}, {"error": "invalid-ir"}, dict(rejected, diagnostics=diagnostic[:-1])):
            self.assertTrue(regression(compat.ALIAS_CASE, probe(legacy, bad, rejected)["status"]["debug"]))
            self.assertTrue(regression(compat.ALIAS_CASE, probe(legacy, rejected, bad)["status"]["release"]))
        self.assertTrue(regression(compat.ALIAS_CASE, probe(dict(legacy, exit=0), rejected, rejected)["status"]["debug"]))
        self.assertIn(compat.CONVERTED_CASE, compat.RUN)
        for status in ("reject-match", "compile-match", "runtime-diff", "over-reject"):
            self.assertTrue(regression(compat.CONVERTED_CASE, status))
        self.assertFalse(regression(compat.CONVERTED_CASE, "run-match"))

    def test_explicit_u64_requires_execution(self):
        name = "numeric/overflow-u64"
        self.assertIn(name, compat.RUN)
        self.assertIn("u64(9223372036854775808)", compat.PROBES[name])
        self.assertIn("u64(18446744073709551615)", compat.PROBES[name])
        results = [{"accepted": True}, {"accepted": False, "diagnostics": ["unsupported"]}, {"accepted": True}]
        output = b"9223372036854775808\n18446744073709551615\n"
        runtime = {"exit": 0, "stdout": output.hex(), "stderr": "", "files": {}}
        with patch.object(compat, "measure", side_effect=results), patch.object(compat, "execute", return_value=runtime):
            row = compat.survey(name, Path("main.nx"), Path("out"))
        self.assertEqual(row["status"], {"debug": "over-reject", "release": "run-match"})
        for status in ("over-reject", "reject-match", "compile-match", "runtime-diff", "invalid-ir"):
            self.assertTrue(regression(name, status))
        self.assertFalse(regression(name, "run-match"))

    def test_struct_returns_and_updates_require_execution(self):
        read, update = "fixtures/js-structs-read", "fixtures/js-structs"
        self.assertNotIn(read, compat.WORKSPACE)
        for name in (read, update):
            self.assertTrue((compat.ROOT / "scripts/bootstrap" / name / "main.nx").is_file())
            self.assertIn(name, compat.RUN)
            self.assertFalse(regression(name, "run-match"))
            for status in ("compile-match", "false-accept", "reject-match", "runtime-diff"):
                self.assertTrue(regression(name, status))

        legacy = {"accepted": False, "diagnostics": [
            "$DIR/main.nx", "22", "5", "class App.change(): 書き込みには MutRef が必要です"]}

        def probe(rust):
            entry = compat.ROOT / "scripts/bootstrap" / update / "main.nx"
            results = [rust] + [{"accepted": True} for _ in range(3)]
            same = {"exit": 0, "stdout": "30", "stderr": "", "files": {}}
            with patch.object(compat, "measure", side_effect=results), \
                    patch.object(compat, "execute", side_effect=[same, dict(same, stdout="31"), same]):
                return compat.survey(update, entry, Path("out"), Path("stages"))

        row = probe(legacy)
        self.assertEqual(row["reference"], "stage1")
        self.assertEqual(row["results"]["rust"], legacy)
        self.assertEqual(row["status"], {"debug": "runtime-diff", "release": "run-match"})
        with self.assertRaises(AssertionError):
            probe(dict(legacy, diagnostics=["$DIR/main.nx", "22", "5", "unrelated rejection"]))

    def test_class_parameters_require_dispatch_and_the_legacy_diagnostic(self):
        name = "fixtures/class-parameters"
        entry = compat.ROOT / "scripts/bootstrap" / name / "main.nx"
        self.assertTrue(entry.is_file())
        self.assertFalse(regression(name, "run-match"))
        for status in ("compile-match", "false-accept", "runtime-diff", "reject-match"):
            self.assertTrue(regression(name, status))

        def probe(column):
            legacy = {"accepted": False, "diagnostics": ["$DIR/editor.nx", "2", column, "{"]}
            results = [legacy] + [{"accepted": True} for _ in range(3)]
            expected = dict(exit=0, stdout=b"dirty\nclean\n".hex(), stderr="", files={})
            wrong = dict(expected, stdout=b"clean\nclean\n".hex())
            with patch.object(compat, "measure", side_effect=results), \
                    patch.object(compat, "execute", side_effect=[expected, expected, wrong]):
                return compat.survey(name, entry, Path("out"), Path("stages"))

        result = probe("14")
        self.assertEqual(result["reference"], "stage1")
        self.assertEqual(result["status"], {"debug": "run-match", "release": "runtime-diff"})
        with self.assertRaises(AssertionError):
            probe("15")

    def test_public_get_requires_generated_ir_and_exact_rust_rejection(self):
        name = "fixtures/public-get"
        entry = compat.ROOT / "scripts/bootstrap" / name / "main.nx"
        self.assert_checked_example(name, entry, [
            "$DIR/public-reads.nx", "21", "30", "struct リテラルには少なくとも 1 フィールドが必要です",
        ])

    def test_incomplete_integer_survey(self):
        probes = {"numeric/overflow", "numeric/overflow-magnitude", "numeric/overflow-u64",
                  "spec/primitives/4", "spec/primitives/4-explicit"}
        for missing in probes:
            entries = [(name, Path("main.nx")) for name in probes - {missing}]
            with TemporaryDirectory() as tmp, patch.object(compat, "cases", return_value=entries), \
                    patch.object(compat, "survey"), patch("sys.argv", ["compat", tmp + "/report.json"]), \
                    patch("argparse.ArgumentParser.error", side_effect=ValueError) as error:
                with self.assertRaises(ValueError):
                    compat.main()
                error.assert_called_once_with("missing integer probe: " + missing)

    def test_outbound_requires_generated_ir_and_exact_rust_rejection(self):
        name = "fixtures/outbound"
        entry = compat.ROOT / "scripts/bootstrap" / name / "main.nx"
        message = "struct リテラルには少なくとも 1 フィールドが必要です"
        self.assertIn("new PublicJson {}", entry.with_name("probe.nx").read_text().splitlines()[58])
        self.assert_checked_example(name, entry, ["$DIR/probe.nx", "59", "31", message],
                                    ["$DIR/probe.nx", "45", "31", message])

    def test_expression_scope_requires_generated_ir_and_exact_rust_rejection(self):
        name = "fixtures/expression-scope"
        entry = compat.ROOT / "scripts/bootstrap" / name / "main.nx"
        self.assert_checked_example(name, entry, ["$DIR/pg.nx", "10", "37", ")"])

    def test_lease_examples_require_generated_ir_and_exact_rust_rejection(self):
        packages = compat.ROOT / "packages/@naxus"
        for name, diag in (
            ("fixtures/pg-lease", [str(packages / "orm/pg-session.nx"), "9", "25", ";"]),
            ("fixtures/resource-pool", [str(packages / "io/resource-pool.nx")
                                      + ": !> extern 専用ファイル名は `*-self.ffi.nx` にしてください"]),
        ):
            self.assert_checked_example(name, compat.ROOT / "scripts/bootstrap" / name / "main.nx", diag)

    def test_pg_queries_requires_generated_ir_and_exact_rust_rejection(self):
        name = "fixtures/pg-queries"
        entry = compat.ROOT / "scripts/bootstrap" / name / "main.nx"
        path = str(compat.ROOT / "packages/@naxus/orm/pg-data.nx")
        self.assert_checked_example(name, entry, [path, "19", "43", ";"])

    def test_paired_examples_compare_identical_native_inputs(self):
        with TemporaryDirectory() as tmp:
            examples = {}
            for name, entry in compat.cases(Path(tmp)):
                if name in ("examples/js/main.nx", "examples/js-calculation/main.nx"):
                    examples[name] = entry
                    if len(examples) == 2:
                        break
            self.assertEqual(len(examples), 2)
            for name, entry in examples.items():
                original = compat.ROOT / name
                self.assertEqual(entry.read_bytes(), original.read_bytes())
                manifest = original.with_name("naxus.toml").read_bytes()
                old = b'target = "js"\n'
                self.assertEqual(manifest.count(old), 1)
                self.assertEqual(entry.with_name("naxus.toml").read_bytes(), manifest.replace(old, b""))
                self.assertTrue(regression(name, "over-reject"))
                self.assertTrue(regression(name, "reject-match"))
                self.assertFalse(regression(name, "compile-match"))

    def test_static_web_requires_generated_ir_and_exact_rust_rejection(self):
        self.assert_web_server_example("examples/static-web/src/main.nx", ["@Available"])

    def test_web_screens_requires_generated_ir_and_exact_rust_rejection(self):
        self.assert_web_server_example("examples/web-screens/src/main.nx", ["$DIR/shell.nx", "3", "8", "("])

    def assert_web_server_example(self, name, former):
        path = compat.ROOT / "packages/@naxus/http/request-io.nx"
        message = ": !> extern 専用ファイル名は `*-self.ffi.nx` にしてください"
        self.assert_checked_example(
            name, compat.ROOT / name, [f"{path}{message}"],
            [f"{path.with_name('other.nx')}{message}"], [f"{path}{message} extra"], former,
        )

    def assert_checked_example(self, name, entry, diag, *other_diagnostics):
        self.assertTrue(entry.is_file())
        legacy = {"accepted": False, "diagnostics": diag}
        ok = {"accepted": True}

        def probe(rust, stage1=ok, debug=ok, release=ok):
            with patch.object(compat, "measure", side_effect=[rust, stage1, debug, release]) as compile_case:
                row = compat.survey(name, entry, Path("out"), Path("stages"))
            self.assertEqual([call.args[:2] for call in compile_case.call_args_list],
                             [(entry, p) for p in ("rust", "stage1", "debug", "release")])
            return row

        row = probe(legacy)
        self.assertEqual(row["reference"], "stage1")
        self.assertEqual(row["status"], {"debug": "compile-match", "release": "compile-match"})
        self.assertFalse(regression(name, "compile-match"))
        failures = probe(legacy, debug=legacy, release={"error": "invalid-ir"})
        self.assertEqual(failures["status"], {"debug": "over-reject", "release": "invalid-ir"})
        self.assertEqual(probe(legacy, stage1=legacy)["status"],
                         {"debug": "false-accept", "release": "false-accept"})
        for status in ("over-reject", "invalid-ir", "reject-match", "false-accept"):
            self.assertTrue(regression(name, status))
        wrong = [diag + ["extra"], diag[:-1] + ["}"], *other_diagnostics]
        if len(diag) == 4:
            wrong.append(diag[:2] + [str(int(diag[2]) + 1), diag[3]])
        with self.assertRaises(AssertionError):
            probe(ok)
        for lines in wrong:
            with self.assertRaises(AssertionError):
                probe(dict(legacy, diagnostics=lines))
        with patch.object(compat, "measure", side_effect=[legacy, ok, ok]):
            raw = compat.survey(name, entry, Path("out"))
        self.assertEqual(raw["status"], {"debug": "false-accept", "release": "false-accept"})

    def test_regressions(self):
        self.assertTrue(regression("arrays/negative", "compile-match"))
        self.assertTrue(regression("arrays/negative", "diagnostic-diff"))
        self.assertFalse(regression("arrays/negative", "reject-match"))
        self.assertTrue(regression("examples/di-scopes/invalid/main.nx", "diagnostic-diff"))
        self.assertTrue(regression("compiler/self", "over-reject"))
        self.assertTrue(regression("fixtures/records", "compile-match"))


if __name__ == "__main__":
    unittest.main()
