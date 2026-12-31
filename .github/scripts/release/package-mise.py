"""Build a relocatable Apple Silicon SDK. No installer or changes to user config."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tarfile
import runpy
import shutil
from tempfile import TemporaryDirectory

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--local-seed-sdk', type=Path,
                    help='start from a trusted self-hosted SDK and write a local test archive only')
seed = parser.parse_args().local_seed_sdk
if seed:
    seed = seed.resolve(strict=True)
ROOT = Path(__file__).resolve().parents[3] / 'compiler'
os.chdir(ROOT)
lsp = ROOT.parent / 'tools/lsp'
if not (lsp/'Cargo.toml').is_file():
    raise SystemExit('Restore tools/lsp to build the SDK.')
if platform.system() != 'Darwin' or platform.machine() != 'arm64':
    raise SystemExit('The preview SDK targets macOS arm64')
# Keep untracked local files out of the distribution. A moved source tree
# must have its resources in the index before replacing a previous archive.
resources = subprocess.check_output(
    ['git', 'ls-files', 'runtime', 'packages/@naxus'], text=True).splitlines()
for required in ('runtime/naxus_rt.c', 'runtime/naxus_llvm.c', 'runtime/naxus_libraries.txt',
                 'packages/@naxus/io/files.nx'):
    if required not in resources:
        raise SystemExit(f'Missing tracked SDK resource: {required}')
subprocess.run(['python3', '-B', 'scripts/build-llvm.py'], check=True)


def metadata(directory):
    return json.loads(subprocess.check_output(
        ['cargo', 'metadata', '--locked', '--format-version', '1',
         '--filter-platform', 'aarch64-apple-darwin'], cwd=directory))


meta = metadata(ROOT)
server_meta = metadata(lsp)
# The Rust compiler is a bootstrap seed. Only the self-hosted archive
# provides editor analysis, with no compiler linked into the LSP.
guard = runpy.run_path(str(lsp/'scripts/check-analyzer.py'))
guard['structure'](lsp, server_meta['packages'])
version = next(p['version'] for p in meta['packages'] if p['name'] == 'naxus')
dist = ROOT / 'out/seed-dist'
dist.mkdir(parents=True, exist_ok=True)
archive = dist / f'naxus-{version}-macos-arm64.tar.gz'
env = os.environ.copy()
env['NAXUS_SDK_VERSION'] = version
env['CARGO_TARGET_DIR'] = str(ROOT / 'out/sdk-target')
env['CARGO_ENCODED_RUSTFLAGS'] = '\x1f'.join([
    f'--remap-path-prefix={Path.home()}=/builder',
    f'--remap-path-prefix={ROOT}=/src/naxus',
    f'--remap-path-prefix={lsp}=/src/naxus-lsp',
    '-Cstrip=symbols',
])
exe = Path(env['CARGO_TARGET_DIR']) / 'release/naxus'
server = exe.with_name('naxus-lsp')


def build_rust_tools():
    # Both release builds share Cargo's target directory and its lock.
    subprocess.run(['cargo', 'build', '--release', '--locked', '--bin', 'naxus'], env=env, check=True)
    assert subprocess.check_output([exe, '--version'], text=True).strip() == f'naxus {version}'
    subprocess.run(['cargo', 'build', '--release', '--locked', '--bin', 'naxus-lsp'],
                   cwd=lsp, env=env, check=True)
    assert subprocess.check_output([server, '--version'], text=True).strip() == f'naxus-lsp {version}'
    if not seed:
        subprocess.run(['cargo', 'build', '--locked', '--bin', 'naxus'], check=True)


files = {
    'bin/naxus-lsp': server,
    'licenses/naxus-lsp/LICENSE': lsp/'LICENSE',
    'bin/naxus': exe,
    'lib/libnaxus_llvm.dylib': Path('target/backend/libnaxus_llvm.dylib'),
    'licenses/LICENSE-LLVM.txt': Path('backend/llvm/LICENSE-LLVM.txt'),
    'licenses/LICENSE-zstd.txt': Path(subprocess.check_output(
        ['brew', '--prefix', 'zstd'], text=True).strip())/'LICENSE',
}
# Only ship tracked resources, never local projects, keys or generated files.
for name in resources:
    if Path(name).suffix in ('.c', '.h', '.S', '.nx') or Path(name).name in ('naxus.toml', 'naxus_libraries.txt'):
        files[name] = Path(name)
for name in ('LICENSE', 'LICENSE-APACHE', 'LICENSE-MIT', 'THIRD_PARTY.md'):
    files['licenses/' + name] = ROOT.parent / name
for package in meta['packages'] + server_meta['packages']:
    if not package['source']:
        continue
    base = Path(package['manifest_path']).parent
    licenses = list(base.glob('LICENSE*'))
    # The proc-macro subcrate ships without the workspace's license files.
    if not licenses and package['name'] == 'tower-lsp-macros':
        parent = next(p for p in server_meta['packages'] if p['name'] == 'tower-lsp')
        if (parent['repository'], parent['license']) == (package['repository'], package['license']):
            licenses = list(Path(parent['manifest_path']).parent.glob('LICENSE*'))
    if not licenses:
        raise SystemExit(f'Missing license for {package["name"]}')
    for path in licenses:
        files[f'licenses/{base.name}/{path.name}'] = path
rust = Path(subprocess.check_output(['rustc', '--print', 'sysroot'], text=True).strip())
notice = rust / 'share/doc/rust/COPYRIGHT-library.html'
if not notice.is_file():
    raise SystemExit('Install rust-docs for the pinned Rust toolchain to include library notices')
files['licenses/rust-library.html'] = notice


def pack(archive, files):
    with archive.with_suffix('.tmp').open('wb') as raw:
        with gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as gz:
            with tarfile.open(mode='w', fileobj=gz) as tar:
                for name, source in sorted(files.items()):
                    if source.is_symlink() or not source.is_file():
                        raise SystemExit(f'Unexpected archive input: {name}')
                    data = source.read_bytes()
                    if str(Path.home()).encode() in data or str(ROOT).encode() in data or str(lsp).encode() in data:
                        raise SystemExit(f'Local path in {name}')
                    info = tarfile.TarInfo(name)
                    info.mode = 0o755 if name.startswith('bin/') else 0o644
                    info.size = len(data)
                    with source.open('rb') as stream:
                        tar.addfile(info, stream)
    archive.with_suffix('.tmp').replace(archive)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix('.gz.sha256').write_text(f'{digest}  {archive.name}\n')
    print(archive, digest)


def check_references(stages):
    subprocess.run(["python3", "-B", "-m", "scripts.compatibility.compat",
                    "--prepare-references", "--stages", stages, stages / "references.json"],
                   check=True)
    return hashlib.sha256((stages / "references.json").read_bytes()).hexdigest()


# The self-hosted stages start from a pinned Naxus compiler, independent of
# the Rust reference tools. Only main CI hands an unpromoted Release stage 2
# candidate to other jobs. Local packages and releases finish all stages here.
sdk_tools = runpy.run_path('scripts/bootstrap/test-sdk.py')
stages = runpy.run_path('scripts/bootstrap/test-stages.py')
split = os.getenv("NAXUS_DEFER_STAGES") == "1"
early = check_references if os.getenv("NAXUS_EARLY_SURVEY") == "1" else None
if split and (seed or not early):
    raise SystemExit("Deferred verification requires a clean bootstrap and the staged survey")
with TemporaryDirectory(dir=ROOT/'out') as folder:
    sdk = Path(folder)/'sdk'
    with ThreadPoolExecutor(max_workers=2) as worker:
        rust = worker.submit(build_rust_tools)
        work = stages['main'](seed, None if split else early, release_only=split)
        if split:
            refs = worker.submit(check_references, work)
        rust.result()
        if split:
            report = json.loads((work / 'report.json').read_bytes())
            print("Assembling CI candidate from Release stage 2", flush=True)
            sdk_tools['assemble_with'](work, sdk, server, work / 'release-2/naxus', report['input'])
            assert sdk_tools['digest'](sdk / 'bin/naxus-compiler') == report['products']['release-2']['naxus']
            report['references'] = refs.result()
            (work / 'report.json').write_text(json.dumps(report))
        else:
            sdk_tools['assemble'](work, sdk, server)
    pack(archive, files)
    if not split:
        subprocess.run(['python3', '-B', lsp/'scripts/check-analyzer.py', '--sdk', sdk], check=True)
        subprocess.run(['python3', '-B', lsp/'scripts/test-analysis.py', sdk, '--issue', '56'],
                       check=True, env=dict(os.environ, NAXUS_DAEMON='off'))
    for source in sdk.rglob('*'):
        if source.is_file():
            files[source.relative_to(sdk).as_posix()] = source
    # The on-demand Migration entry is a POSIX script. Only this exact
    # source can be packaged without a Mach-O signature.
    launcher = sdk/'bin/naxus-migrate'
    source = ROOT.parent/'cli/migrate/naxus-migrate'
    if (source.is_symlink() or launcher.is_symlink() or not os.access(launcher, os.X_OK)
            or launcher.read_bytes() != source.read_bytes() or not source.read_bytes().startswith(b'#!/bin/sh\n')):
        raise SystemExit('Invalid Migration launcher')
    subprocess.run(['/bin/sh', '-n', launcher], check=True)
    for binary in (sdk/'bin').iterdir():
        if binary != launcher:
            subprocess.run(['codesign', '--verify', '--strict', binary], check=True)
    for tool, expected in [('naxus', f'naxus {version} (self-hosted)'), ('naxus-pm', f'pm {version}')]:
        assert subprocess.check_output([sdk/'bin'/tool, '--version'], text=True).strip() == expected
    release = ROOT/'out'/('local-dist' if seed else 'dist')/archive.name
    release.parent.mkdir(exist_ok=True)
    pack(release, files)
    if not seed:
        # All source checks use this exact package in a fresh directory.
        candidate = work / 'candidate'
        candidate.mkdir()
        subprocess.run(['tar', '-xzf', release], cwd=candidate, check=True)
        for name, source in files.items():
            assert (candidate / name).read_bytes() == source.read_bytes(), name
        shutil.copytree(candidate/'bin', ROOT/'out/self-hosted/bin', dirs_exist_ok=True)
        (ROOT/'out/self-hosted/stages').write_text(str(work) + '\n')
