"""Resource ownership and expression-scope errors on a development SDK."""
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import subprocess
import sys

FIXTURES = Path(__file__).parent / 'fixtures'


def verify(sdk, work):
    compiler = sdk / 'bin/naxus-compiler'
    source = work / 'resource'
    copytree(FIXTURES / 'resource-pool', source)
    for mode, flags in [('debug', []), ('release', ['--release'])]:
        output = work / mode
        subprocess.run([compiler, 'build', source / 'main.nx', sdk, output, *flags], check=True)
        p = subprocess.run([output / 'naxus'], capture_output=True, text=True, timeout=5)
        assert (p.returncode, p.stdout) == (0, 'ok\n'), (mode, p.returncode, p.stdout, p.stderr)
        print(mode, "private leases, stale tickets, key checks, lost and returned values OK")

    # Borrowing a pool, reservation, or operation does not permit saving its handle.
    for ty in ('ResourcePool', 'ResourceLease', 'ResourceUse'):
        (source / 'main.nx').write_text(
            f"import {{ {ty} }} from '@naxus/io/resource-pool';\n"
            f"class App {{ private saved: NativeHandle<{ty}>?; run() {{ return 0.0; }} }}\n")
        p = subprocess.run([compiler, 'check', source / 'main.nx', sdk / 'packages'],
                           capture_output=True, text=True)
        assert p.returncode and "unsupported service field" in p.stdout + p.stderr, (ty, p.stdout, p.stderr)


if __name__ == '__main__':
    with TemporaryDirectory() as temp:
        verify(Path(sys.argv[1]).resolve(), Path(temp))
