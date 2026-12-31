"""Exercise the main-only build cache without invoking any compiler."""
import os
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


cached_build = runpy.run_path("compiler/scripts/bootstrap/ci_cache.py")["cached_build"]


class Toolchain(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cache = self.root / "key"
        env = patch.dict(os.environ, NAXUS_CI_TOOLCHAIN=str(self.cache))
        env.start()
        self.addCleanup(env.stop)
        self.outputs = ("main.ll", "main.o", "naxus")
        self.builds = 0

    def compile(self, folder, source="a", fail=False):
        dest = self.root / folder

        def build():
            self.builds += 1
            dest.mkdir()
            for name in self.outputs:
                (dest / name).write_text(source)
                if fail:
                    raise RuntimeError("build failed")
            (dest / "naxus").chmod(0o755)

        cached_build("standard", [source], dest, self.outputs, build)
        for name in self.outputs:
            self.assertEqual((dest / name).read_text(), source)
        self.assertTrue(os.access(dest / "naxus", os.X_OK))

    def test_hits_and_changes(self):
        self.compile("cold")
        self.compile("warm")
        self.assertEqual(self.builds, 1)
        self.compile("changed", "b")
        self.assertEqual(self.builds, 2)
        self.cache.rename(self.root / "different-key")
        os.environ["NAXUS_CI_TOOLCHAIN"] = str(self.root / "different-key")
        self.compile("new-runner", "b")
        self.assertEqual(self.builds, 3)

    def test_check_every_product_and_manifest(self):
        self.compile("cold")
        for name in (*self.outputs, "manifest.json"):
            (self.cache / "standard" / name).write_text("corrupt")
            self.compile(name)
        (self.cache / "standard/main.o").unlink()
        self.compile("incomplete")
        self.assertEqual(self.builds, 6)

    def test_failed_build_cannot_populate_cache(self):
        with self.assertRaisesRegex(RuntimeError, "build failed"):
            self.compile("failed", fail=True)
        self.assertFalse(self.cache.exists())
        self.compile("fresh")
        self.assertEqual(self.builds, 2)

    def test_disabled(self):
        os.environ["NAXUS_CI_TOOLCHAIN"] = ""
        self.compile("first")
        self.compile("second")
        self.assertFalse(self.cache.exists())
        self.assertEqual(self.builds, 2)


if __name__ == "__main__":
    unittest.main()
