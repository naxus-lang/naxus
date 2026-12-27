"""Identify the actual SDK inputs before comparing Web behavior."""
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory


def fingerprint(folder):
    digest = sha256()
    for path in sorted(folder.rglob('*')):
        if path.is_file():
            digest.update(path.relative_to(folder).as_posix().encode() + b'\0')
            digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def preflight(sdk, *, run_js):
    cli = sdk / 'bin/naxus'
    with TemporaryDirectory(prefix='naxus-baseline-') as tmp:
        root = Path(tmp).resolve()

        def run(step, cwd, *args):
            try:
                result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise SystemExit(f'SDK preflight: {step}: {error}') from error
            if result.returncode:
                raise SystemExit(f'SDK preflight: {step} failed ({result.returncode}): '
                                 f'{result.stdout}{result.stderr}')
            return result.stdout.strip()

        for tool in (cli, sdk / 'bin/naxus-compiler'):
            version = run(tool.name, root, tool, '--version')
            print(f'{tool.name}: {version} sha256={sha256(tool.read_bytes()).hexdigest()}', flush=True)
        for name in ('packages', 'runtime'):
            folder = sdk / name
            if not folder.is_dir():
                raise SystemExit(f'SDK preflight: missing {name}')
            print(f'{name} sha256={fingerprint(folder)}', flush=True)
        run('doctor', root, cli, 'doctor')
        print('SDK preflight: doctor OK', flush=True)
        native = root / 'native'
        native.mkdir()
        (native / 'naxus.toml').write_text('name="hello"\nversion="1"\nentry="main.nx"\n')
        (native / 'main.nx').write_text('class App { run() { return "Hello, Naxus!"; } }')
        run('Native build', native, cli, 'build', '--release')
        if run('Native execution', native, native / 'out/release/hello') != 'Hello, Naxus!':
            raise SystemExit('SDK preflight: Native output mismatch')
        print('SDK preflight: Native Release OK', flush=True)
        example = Path(__file__).resolve().parents[2] / 'examples/js'
        web = root / 'js'
        web.mkdir()
        for name in ('main.nx', 'naxus.toml'):
            shutil.copyfile(example / name, web / name)
        run('JS build', web, cli, 'build', '--release')
        module = web / 'out/release/main.mjs'
        if not module.is_file():
            raise SystemExit('SDK preflight: missing JS output')
        if run_js and run('JS execution', web, 'node', module) != 'Hello, Naxus!':
            raise SystemExit('SDK preflight: JS output mismatch')
        print('SDK preflight: JS Release', 'execution OK' if run_js else 'build OK', flush=True)
