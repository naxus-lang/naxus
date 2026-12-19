"""Build a relocatable Apple Silicon SDK. No installer or changes to user config."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
if platform.system() != 'Darwin' or platform.machine() != 'arm64':
    raise SystemExit('M25.2 targets macOS arm64')
subprocess.run(['python3', '-B', 'scripts/build-llvm.py'], check=True)
meta = json.loads(subprocess.check_output(['cargo', 'metadata', '--locked', '--format-version', '1']))
version = next(p['version'] for p in meta['packages'] if p['name'] == 'naxus')
dist = ROOT / 'out/dist'
dist.mkdir(parents=True, exist_ok=True)
archive = dist / f'naxus-{version}-macos-arm64.tar.gz'
env = os.environ.copy()
env['CARGO_TARGET_DIR'] = str(ROOT / 'out/sdk-target')
env['CARGO_ENCODED_RUSTFLAGS'] = '\x1f'.join([
    f'--remap-path-prefix={Path.home()}=/builder',
    f'--remap-path-prefix={ROOT}=/src/naxus',
    '-Cstrip=symbols',
])
subprocess.run(['cargo', 'build', '--release', '--locked', '--bin', 'naxus'], env=env, check=True)
exe = Path(env['CARGO_TARGET_DIR']) / 'release/naxus'
assert subprocess.check_output([exe, '--version'], text=True).strip() == f'naxus {version}'
files = {
    'bin/naxus': exe,
    'lib/libnaxus_llvm.dylib': Path('target/backend/libnaxus_llvm.dylib'),
    'licenses/LICENSE-LLVM.txt': Path('backend/LICENSE-LLVM.txt'),
    'licenses/LICENSE-zstd.txt': Path(subprocess.check_output(
        ['brew', '--prefix', 'zstd'], text=True).strip())/'LICENSE',
}
# Only ship tracked resources, never local projects, keys or generated files.
for name in subprocess.check_output(['git', 'ls-files', 'runtime', 'packages/@naxus'], text=True).splitlines():
    if Path(name).suffix in ('.c', '.h', '.S', '.nx'):
        files[name] = Path(name)
for name in ('LICENSE', 'LICENSE-APACHE', 'LICENSE-MIT', 'THIRD_PARTY.md'):
    files['licenses/' + name] = Path(name)
for package in meta['packages']:
    if not package['source']:
        continue
    base = Path(package['manifest_path']).parent
    licenses = list(base.glob('LICENSE*'))
    if not licenses:
        raise SystemExit(f'Missing license for {package["name"]}')
    for path in licenses:
        files[f'licenses/{base.name}/{path.name}'] = path
rust = Path(subprocess.check_output(['rustc', '--print', 'sysroot'], text=True).strip())
notice = rust / 'share/doc/rust/COPYRIGHT-library.html'
if not notice.is_file():
    raise SystemExit('Install rust-docs for the pinned Rust toolchain to include library notices')
files['licenses/rust-library.html'] = notice
with archive.with_suffix('.tmp').open('wb') as raw:
    with gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as gz:
        with tarfile.open(mode='w', fileobj=gz) as tar:
            for name, source in sorted(files.items()):
                if source.is_symlink() or not source.is_file():
                    raise SystemExit(f'Unexpected archive input: {name}')
                data = source.read_bytes()
                if str(Path.home()).encode() in data or str(ROOT).encode() in data:
                    raise SystemExit(f'Local path in {name}')
                info = tarfile.TarInfo(name)
                info.mode = 0o755 if name == 'bin/naxus' else 0o644
                info.size = len(data)
                with source.open('rb') as stream:
                    tar.addfile(info, stream)
archive.with_suffix('.tmp').replace(archive)
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
archive.with_suffix('.gz.sha256').write_text(f'{digest}  {archive.name}\n')
print(archive, digest)
