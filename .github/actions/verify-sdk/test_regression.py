"""Exercise scheduling and error propagation without building an SDK."""
import contextlib
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

import regression


class Scheduling(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    def test_real_plan(self):
        # Require real overlap without relying on a timing threshold.
        plan = list(regression.checks(Path("/candidate"), self.work))
        comparison = self.work / "comparison"
        # The survey occupies two slots. The other two compilation-heavy
        # checks must wait, but both smaller checks can start immediately.
        first = {"build-comparison", "survey-compat", "check-examples", "check-architecture"}
        barrier = Barrier(len(first), timeout=10)
        seen = []

        def run(check, log):
            log.touch()
            seen.append(check.name)
            if check.name in first:
                barrier.wait()
            if check.name == "build-comparison":
                comparison.mkdir()
            elif comparison in check.command:
                self.assertTrue(comparison.is_dir())
                self.assertEqual(check.requires, "build-comparison")
            else:
                self.assertFalse(check.requires)
            return 0, 0

        with patch.object(regression, "run", run), contextlib.redirect_stdout(io.StringIO()):
            regression.verify(plan, self.work)
        self.assertCountEqual(seen, [c.name for c in plan])
        self.assertEqual(set(seen[:len(first)]), first)
        parsers = [c.command[-4:] for c in plan if "check-parser-project" in c.command]
        self.assertCountEqual(parsers, [("--fixture", f, "--profile", p)
                                        for f in ("legacy", "workspace") for p in ("debug", "release")])

    def test_waiting_consumer_does_not_occupy_a_slot(self):
        ready = Barrier(2, timeout=10)
        plan = [regression.Check("build", ()), regression.Check("consume", (), requires="build"),
                regression.Check("independent", ())]

        def run(check, log):
            log.touch()
            marker = self.work / "ready"
            if check.name == "consume":
                self.assertTrue(marker.exists())
            else:
                ready.wait()
                if check.name == "build":
                    marker.touch()
            return 0, 0

        with patch.object(regression, "run", run), contextlib.redirect_stdout(io.StringIO()):
            regression.verify(plan, self.work, workers=2)

    def test_failures_do_not_hide_independent_checks(self):
        def check(name, code, requires=""):
            return regression.Check(name, (sys.executable, "-c", code), requires=requires)

        plan = [check("producer", "raise SystemExit(7)"),
                check("dependent", "print('unexpected')", "producer"),
                regression.Check("missing", (self.work / "unavailable",)),
                check("other", "raise SystemExit(2)"),
                check("last", "print('still running')")]
        with contextlib.redirect_stdout(io.StringIO()) as log, self.assertRaises(SystemExit):
            regression.verify(plan, self.work, workers=2)
        output = log.getvalue()
        for message in ("producer exited with 7", "dependent blocked by producer",
                        "Could not start missing", "other exited with 2", "still running"):
            self.assertIn(message, output)
        self.assertNotIn("unexpected", output)

    def test_separate_temporary_directories_and_logs(self):
        command = (sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())")
        plan = [regression.Check(name, command) for name in ("first", "second")]
        with contextlib.redirect_stdout(io.StringIO()):
            regression.verify(plan, self.work)
        directories = {Path((self.work / f"{c.name}.log").read_text().strip()) for c in plan}
        self.assertEqual(len(directories), 2)
        for directory in directories:
            self.assertFalse(directory.exists())

    def test_repeated_or_empty_plan_is_an_error(self):
        check = regression.Check("duplicate", ())
        for plan in ([], [check, check]):
            with self.assertRaises(ValueError):
                regression.verify(plan, self.work)


if __name__ == "__main__":
    unittest.main()
