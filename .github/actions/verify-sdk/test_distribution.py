"""Check fail-closed SDK handoff and the independent consumers without a build."""
import io
import json
import os
import runpy
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import transfer


class Distribution(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)

    def test_relocate_and_verify(self):
        sdk = Path("workspace/candidate")
        (sdk / "bin").mkdir(parents=True)
        for name in ("naxus", "naxus-compiler", "naxus-lsp"):
            (sdk / "bin" / name).write_text(name)
        archive = Path("sdk.tar.gz")
        archive.write_bytes(b"archive")
        for name in ("runtime", "packages"):
            (Path("compiler") / name).mkdir(parents=True)
        transfer.EDITOR.mkdir(parents=True)
        (transfer.EDITOR / "package.json").write_text('{"version":"1"}')
        bundle = Path("checks.tar.gz")
        report = dict(head="commit", directory="naxus-bootstrap-test", archive=transfer.digest(archive))
        with tarfile.open(bundle, "w:gz") as output:
            for item in ("report.json", *transfer.STAGE_FILES, "rust/bin/naxus", *transfer.inputs(archive.name)):
                body = json.dumps(report).encode() if item == "report.json" else b"input"
                info = tarfile.TarInfo(str(item))
                info.mode = 0o755
                info.size = len(body)
                output.addfile(info, io.BytesIO(body))
        with patch.object(transfer.subprocess, "check_output", return_value="other"):
            with self.assertRaises(ValueError):
                transfer.restore(archive, bundle, sdk)
        with patch.object(transfer.subprocess, "check_output", return_value="commit"):
            archive.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                transfer.restore(archive, bundle, sdk)
            self.assertFalse(transfer.OUT.exists())
            archive.write_bytes(b"archive")
            transfer.restore(archive, bundle, sdk)
        stages = Path((transfer.SDK / "stages").read_text().strip())
        self.assertEqual((stages / "candidate").resolve(), sdk.resolve())
        for original in (sdk / "bin").iterdir():
            restored = transfer.SDK / "bin" / original.name
            self.assertEqual(restored.read_bytes(), original.read_bytes())
        self.assertTrue(os.access(stages / "rust/bin/naxus", os.X_OK))
        for name in ("runtime", "packages"):
            self.assertTrue((stages / "rust" / name).samefile(Path("compiler") / name))
        for name in transfer.STAGE_FILES:
            self.assertEqual((stages / name).read_bytes(), b"input")

    def test_stage_inputs_and_all_release_products_must_match(self):
        path = Path(__file__).resolve().parents[3] / "compiler/scripts/bootstrap/test-stages.py"
        verify = runpy.run_path(str(path))["verify_handoff"]
        work = Path("stages")
        files = ("stage0", "standard-compiler/naxus", "stage1/naxus", "candidate/bin/naxus-compiler",
                 "release-2/main.ll", "release-2/main.o", "release-2/naxus")
        for name in files:
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"original")
        digest = transfer.digest(work / "stage0")
        products = {name: digest for name in ("main.ll", "main.o", "naxus")}
        previous = dict(head="head", input={}, origin={"standard": {"compiler": digest}},
                        stage0=digest, stage1=digest, products={"release-2": products})
        with patch.dict(verify.__globals__, output=lambda *a: "head", snapshot=lambda *a: {}):
            verify(work, previous)
            with self.assertRaises(AssertionError):
                verify(work, dict(previous, input={"unexpected": digest}))
            for name in files:
                with self.subTest(name=name):
                    (work / name).write_bytes(b"changed")
                    with self.assertRaises(AssertionError):
                        verify(work, previous)
                    (work / name).write_bytes(b"original")

    def test_checks_overlap_and_propagate_each_failure(self):
        script = Path(__file__).resolve().with_name("check-group.sh")
        Path("compiler").mkdir()
        binary = Path("candidate/bin")
        binary.mkdir(parents=True)
        cli = binary / "naxus"
        cli.write_text("""#!/bin/bash
set -eu
if [[ "$1" == doctor ]]; then
  for ((i=0;i<100;i++)); do
    if [[ -e "$RUNNER_TEMP/started" ]]; then break; fi
    sleep .02
  done
  test -e "$RUNNER_TEMP/started"
fi
test "$FAIL" != "$1"
""")
        cli.chmod(0o755)
        python = binary / "python3"
        python.write_text("""#!/bin/bash
set -eu
case "$2" in
  */regression.py) touch "$RUNNER_TEMP/started"; check=regression ;;
  */test-m25.py) check=${3:-seed} ;;
  */check-analyzer.py) check=analyzer ;;
  */test-analysis.py) check=analysis ;;
  */test-release.py) check=release-test ;;
  */release.py) check=release ;;
  *) exit 2 ;;
esac
test "$FAIL" != "$check"
""")
        python.chmod(0o755)
        for failed in ("", "doctor", "check", "analyzer", "analysis", "regression",
                       "seed", "--self-hosted", "release-test", "release"):
            with self.subTest(failed=failed):
                env = dict(os.environ, FAIL=failed, RUNNER_TEMP=str(Path.cwd()),
                           PATH=str(binary.resolve()) + os.pathsep + os.environ["PATH"])
                status = subprocess.run(["bash", script, "compiler"], env=env, timeout=10)
                self.assertTrue(Path("started").exists())
                Path("started").unlink()
                self.assertEqual(status.returncode == 0, not failed)


if __name__ == "__main__":
    unittest.main()
