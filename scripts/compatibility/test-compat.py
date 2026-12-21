"""Keep the differential survey from silently counting incomplete tests as matches."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from subprocess import CompletedProcess

from scripts.compatibility.compat import compare, diagnostics, measure, regression


class Compatibility(unittest.TestCase):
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

    def test_application_regression(self):
        self.assertTrue(regression("examples/web-pg/main.nx", "over-reject"))
        self.assertFalse(regression("examples/web-pg/main.nx", "compile-match"))

    def test_regressions(self):
        self.assertTrue(regression("arrays/negative", "compile-match"))
        self.assertTrue(regression("arrays/negative", "diagnostic-diff"))
        self.assertFalse(regression("arrays/negative", "reject-match"))
        self.assertTrue(regression("examples/di-scopes/invalid/main.nx", "diagnostic-diff"))
        self.assertTrue(regression("compiler/self", "over-reject"))
        self.assertTrue(regression("fixtures/records", "compile-match"))


if __name__ == "__main__":
    unittest.main()
