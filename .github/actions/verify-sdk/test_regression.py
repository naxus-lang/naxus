"""Exercise scheduling and error propagation without building an SDK."""
import contextlib
import io
from dataclasses import replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

import regression


class Scheduling(unittest.TestCase):
    def test_source_checks_need_no_candidate(self):
        sdk = Path("/candidate")
        early = list(regression.source_checks())
        later = list(regression.candidate_checks(sdk, self.work))
        expected = {"parser-legacy-release", "test-compat"}
        expected.update(suite + "-structure" for suite in (
            "analysis", "integer", "layout", "public-condition", "retired-requires",
            "navigation", "reference", "entry-navigation"))
        self.assertCountEqual([c.name for c in early], expected)
        for check in early:
            self.assertFalse(check.requires)
            self.assertNotIn(sdk, check.command)
        self.assertFalse(expected.intersection(c.name for c in later))
        self.assertCountEqual(early + later, regression.checks(sdk, self.work))

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    def test_distributed_checks_are_complete_and_self_contained(self):
        sdk = Path("/candidate")
        assigned = []
        self.assertEqual(len(regression.GROUPS), 5)
        for group in regression.GROUPS:
            self.assertEqual(regression.group_workers(group), 2 if group == "compiler" else 3)
            plan = regression.group_checks(sdk, self.work, group)
            self.assertTrue(plan)
            names = {c.name for c in plan}
            for check in plan:
                self.assertTrue(names.issuperset(check.dependencies()))
                self.assertLessEqual(check.compile_slots, 2)
                if group in ("web", "generation"):
                    self.assertNotEqual(check.command[0], "mise")
            assigned.extend(plan)
        original = list(regression.candidate_checks(sdk, self.work))
        self.assertCountEqual([c.name for c in assigned], ["bootstrap-stages", *(c.name for c in original)])
        survey, = (c for c in assigned if c.name == "survey-compat")
        self.assertEqual(survey.dependencies(), ("bootstrap-stages",))
        baseline = {c.name: c for c in original}
        for check in assigned:
            if check.name == "bootstrap-stages":
                continue
            expected = baseline[check.name]
            if check.name.startswith("parser-workspace-"):
                command = ("env", f"NAXUS_VERIFY_SDK={sdk}", "python3", "-B",
                           "scripts/architecture/test-parser.py", *expected.command[4:])
                expected = replace(expected, cwd="compiler", command=command)
            elif check == survey:
                expected = replace(expected, requires=("bootstrap-stages",))
            self.assertEqual(check, expected)
        compiler = regression.group_checks(sdk, self.work, "compiler")
        self.assertTrue({"survey-compat", "check-examples", "check-architecture", "parser-legacy-debug"} <= {c.name for c in compiler})
        workflow = Path(__file__).resolve().parents[2] / "workflows/preview.yml"
        self.assertIn("group: [" + ", ".join(regression.GROUPS) + "]", workflow.read_text())

    def test_failed_bootstrap_blocks_only_the_survey(self):
        plan = regression.group_checks(Path("/candidate"), self.work, "compiler")
        ran = []

        def run(check, log):
            log.touch()
            ran.append(check.name)
            return int(check.name == "bootstrap-stages"), 0

        with patch.object(regression, "run", run), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(SystemExit, "bootstrap-stages.*blocked: .*survey-compat"):
                regression.verify(plan, self.work, workers=2)
        self.assertCountEqual(ran, [c.name for c in plan if c.name != "survey-compat"])

    def test_real_plan(self):
        # Require real overlap without relying on a timing threshold.
        plan = list(regression.checks(Path("/candidate"), self.work))
        comparison = self.work / "comparison"
        # The survey occupies two slots. Four compiler jobs use five
        # slots, leaving another five for shorter jobs.
        first = {"build-comparison", "survey-compat", "generation-prepare",
                 "parser-workspace-release-unit", "check-examples", "check-architecture",
                 "text-storage", "json-list-integers", "layout-abi"}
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
            elif check.name.startswith("generation-"):
                self.assertEqual(check.command[-3], check.name.removeprefix("generation-"))
                self.assertEqual(check.command[-1], self.work / "generation")
                for dep in check.dependencies():
                    self.assertTrue((self.work / dep).exists())
                (self.work / check.name).touch()
            else:
                self.assertFalse(check.requires)
            return 0, 0

        with patch.object(regression, "run", run), contextlib.redirect_stdout(io.StringIO()):
            regression.verify(plan, self.work)
        self.assertCountEqual(seen, [c.name for c in plan])
        self.assertEqual(set(seen[:len(first)]), first)
        parsers = [c.command[4:] for c in plan if "check-parser-project" in c.command]
        expected = [("--fixture", f, "--profile", p) for f in ("legacy", "workspace")
                    for p in ("debug", "release") if (f, p) != ("workspace", "release")]
        expected.extend(("--fixture", "workspace", "--profile", "release", "--part", part)
                        for part in ("unit", "compiler-spec", "project-spec"))
        self.assertCountEqual(parsers, expected)
        self.assertCountEqual([c.command[-1] for c in plan if "check-self-hosting" in c.command],
                              ["--driver-only", "--tokens-only", "--cases-only"])

    def test_generation_needs_each_builder(self):
        plan = [c for c in regression.candidate_checks(Path("/sdk"), self.work)
                if c.name.startswith("generation-")]
        self.assertCountEqual([c.name for c in plan], ["generation-" + p for p in
                              ("prepare", "compiler", "editor", "daemon", "verify")])
        seen = []

        def run(check, log):
            log.touch()
            seen.append(check.name)
            return int(check.name == "generation-editor"), 0

        with patch.object(regression, "run", run), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(SystemExit, "blocked: .*generation-verify"):
                regression.verify(plan, self.work)
        self.assertCountEqual(seen, [c.name for c in plan if c.name != "generation-verify"])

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
