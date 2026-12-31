"""Link the pinned mise LLVM archives into a relocatable macOS arm64 backend."""
from pathlib import Path
import hashlib
import os
import platform
import runpy
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
os.chdir(root)
if platform.system() != 'Darwin' or platform.machine() != 'arm64':
    raise SystemExit('The packaged LLVM backend currently targets macOS arm64')


def output(*args):
    return subprocess.check_output(args, text=True).strip()


version = Path('backend/llvm/VERSION').read_text().strip()
if output('llvm-config', '--version') != version:
    raise SystemExit(f'Expected LLVM {version}. Run mise install.')
llvm = Path(output('llvm-config', '--prefix'))
zstd = Path(output('brew', '--prefix', 'zstd'))
sdk = output('xcrun', '--sdk', 'macosx', '--show-sdk-path')
libs = output('llvm-config', '--link-static', '--libs', 'aarch64', 'passes', 'irreader').split()
# Passing -L<llvm>/lib would also select LLVM's private libc++/libunwind.
archives = [llvm/'lib'/f'lib{lib[2:]}.a' for lib in libs]
inputs = [Path(__file__), Path("backend/llvm/include/naxus_llvm.h"), Path('backend/llvm/src/llvm.c'), zstd/'lib/libzstd.a', *archives]
if sys.argv[1:] == ["--cache-key"]:
    # A checkout's mtimes cannot identify inputs on a different runner.
    fingerprint = hashlib.sha256()
    for value in (version, platform.platform(), os.getenv("ImageVersion", ""), sdk,
                  output("xcrun", "--show-sdk-version"), output("xcrun", "clang", "--version"),
                  output("xcrun", "--find", "ld"), output("sw_vers", "-buildVersion")):
        fingerprint.update(value.encode() + b'\0')
    for path in [*inputs, llvm/'lib/libLTO.dylib', Path("scripts/bootstrap/seed.py"),
                 Path("scripts/bootstrap/ci_cache.py"), Path("scripts/bootstrap/test-stages.py")]:
        fingerprint.update(path.name.encode() + b'\0')
        fingerprint.update(hashlib.sha256(path.read_bytes()).digest())
    print("key=" + fingerprint.hexdigest())
    raise SystemExit(0)
dest = Path('target/backend')
dest.mkdir(parents=True, exist_ok=True)
lib = dest/'libnaxus_llvm.dylib'
stamp = dest/'build-id'
key = hashlib.sha256(str((version, sdk, [(p, p.stat().st_mtime_ns, p.stat().st_size)
                                         for p in inputs])).encode()).hexdigest()
if lib.exists() and stamp.exists() and stamp.read_text() == key:
    print(f'LLVM {version} backend up to date')
    raise SystemExit(0)


def link(path):
    subprocess.run(['xcrun', 'clang', '-Wl,-lto_library,' + str(llvm/'lib/libLTO.dylib'), '-isysroot', sdk, '-dynamiclib', '-O2',
                    '-I', llvm/'include', 'backend/llvm/src/llvm.c', *archives,
                    '-lc++', '-lz', '-lxml2', zstd/'lib/libzstd.a',
                    '-Wl,-dead_strip,-exported_symbol,_nx_llvm_version_v1,-exported_symbol,_nx_llvm_emit_v2',
                    '-install_name', '@rpath/' + lib.name, '-o', path], check=True)
    subprocess.run(['xcrun', 'strip', '-x', path], check=True)
    subprocess.run(['codesign', '--force', '-s', '-', path], check=True)


with tempfile.TemporaryDirectory(dir=dest) as tmp:
    path = Path(tmp)/lib.name
    cached_build = runpy.run_path('scripts/bootstrap/ci_cache.py')['cached_build']
    cached_build('llvm', [version, sdk], Path(tmp), (lib.name,), lambda: link(path))
    subprocess.run(['codesign', '--verify', '--strict', path], check=True)
    for dependency in output('otool', '-L', path).splitlines()[2:]:
        if not dependency.strip().startswith(('/usr/lib/', '/System/Library/')):
            raise SystemExit(f'Unexpected backend dependency: {dependency}')
    path.replace(lib)
    stamp.write_text(key)
print(f'Ready: {lib} with LLVM {version}')
