"""Run the local SDK checks using the previous and current stage evidence."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser()
    for name in ("previous", "current", "archives", "destination"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.destination.exists():
        parser.error("use a fresh SDK destination")
    env = os.environ.copy()
    env.pop("NAXUS_SDK", None)

    def check(name, *arguments):
        subprocess.run([sys.executable, "-B", Path(__file__).with_name(name), *arguments],
                       env=env, check=True)

    check("test-previous.py", args.previous, args.current)
    subprocess.run(["cargo", "build", "--release", "--locked"], cwd=ROOT.parent / "tools/lsp",
                   env={**os.environ, "NAXUS_SDK_VERSION": "0.1.0-dev"}, check=True)
    check("test-sdk.py", args.current, args.archives, "--keep", args.destination)
    check("test-driver.py", args.destination)
    check("test-workspace.py", args.destination)
    check("test-web-assembly.py", args.destination)
    check("test-web-styles.py", args.destination)
    check("test-web-rendering.py", args.destination)
    check("test-api-controllers.py", args.destination)
    check("test-entry-diagnostics.py", args.destination)
    check("test-public-modules.py", args.destination)
    check("test-native-values.py", args.destination)
    check("test-native-requirements.py", args.destination)
    check("test-registry.py", args.destination)
    check("test-module-libraries.py", args.destination)
    check("test-package-definitions.py", args.destination)
    # Historical generator pairs require the private manifest policy.
    with TemporaryDirectory() as folder:
        comparison = Path(folder) / "sdk"
        check("build-comparison.py", args.destination, comparison)
        check("test-web-screens.py", args.destination, "--comparison", comparison)
        check("test-resolved-dependencies.py", comparison)
        check("test-class-parameters.py", comparison)
        check("test-native-links.py", comparison)
        check("test-list-fields.py", args.destination, comparison)
        check("test-struct-init.py", args.destination, comparison)
    check("test-expression-scope.py", args.destination)
    check("test-record-fields.py", args.destination)
    check("test-schema.py", args.destination)
    check("test-c-abi.py", args.destination)
    check("test-native-handles.py", args.destination)
    check("test-pg-sdk.py", args.destination)
    check("test-request-methods.py", args.destination)
    check("test-daemon.py", args.destination)
    check("test-suites.py", args.destination / "bin/naxus")


if __name__ == "__main__":
    main()
