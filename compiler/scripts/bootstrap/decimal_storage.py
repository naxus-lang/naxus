"""Compile the private Decimal archive member using the checked Naxus compiler."""
from pathlib import Path
import argparse
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = {'naxus_decimal_read', 'naxus_decimal_try_cmp', 'naxus_decimal_calc'} | {'naxus_decimal_parse', 'naxus_decimal_cmp', 'naxus_decimal_from_int'}


def lower(source, output):
    from list_member import storage_lowering
    # Integer conversion needs more than one combine iteration on LLVM 20.
    # Keep both the fixpoint check and the verifier enabled.
    flags = storage_lowering(PUBLIC)
    flags[0] = flags[0].replace('instcombine', 'instcombine<max-iterations=8>')
    subprocess.run(['opt', *flags, '-S', source, '-o', output], check=True)


def storage(sdk, work, tracked=False, compiler=None, standard=ROOT / 'standard'):
    """Lower the checked LP64 specialization with the List byte primitives."""
    from instrument import instrument
    compiler = compiler or sdk / 'bin/naxus-compiler'
    packages = work / 'packages'
    decimal = standard / 'decimal'
    memory = standard / 'list'
    # The private unit uses relative imports. It is not an installed
    # @naxus package and must never make raw addresses importable by apps.
    packages.mkdir(parents=True)
    source = work / 'unit'
    source.mkdir()
    for name in ('decimal-storage.nx', 'output-ffi.nx'):
        shutil.copy2(decimal / name, source)
    shutil.copy2(memory / 'memory-ffi.nx', source)
    shutil.copy2(sdk / 'packages/@naxus/math/decimal-rounding.nx', source)
    entry = source / 'main.nx'
    shutil.copy2(decimal / 'entry.nx', entry)
    module = work / 'module.ll'
    subprocess.run([compiler, 'compile', entry, packages, module], check=True, cwd=work)
    ir = module.read_text()
    assert '@naxus_decimal_' not in ir and '@nx.decimal.' not in ir
    raw, linked, output = work / 'raw.ll', work / 'linked.bc', work / 'storage.ll'
    sysroot = subprocess.check_output(['xcrun', '--show-sdk-path'], text=True).strip()
    flags = ['-include', ROOT / 'scripts/track-alloc.h'] if tracked else []
    subprocess.run(['clang', '-isysroot', sysroot, '-I', sdk / 'runtime', *flags, '-O0',
                    '-mcpu=generic', '-Xclang', '-disable-O0-optnone', '-emit-llvm', '-S',
                    memory / 'raw-memory.c', '-o', raw], check=True)
    layout = [s for s in raw.read_text().splitlines() if s.startswith('target ')]
    assert len(layout) == 2 and 'target datalayout' not in ir and 'target triple' not in ir
    module.write_text('\n'.join([*layout, ir, (decimal / 'abi.ll').read_text()]))
    if tracked:
        instrument(module)
    subprocess.run(['llvm-link', raw, module, '-o', linked], check=True)
    lower(linked, output)
    ir = output.read_text()
    assert '@main(' not in ir and not re.search(r'@naxus_(list|map)_', ir)
    assert set(re.findall(r'define [^@]*@(naxus_decimal_\w+)\(', ir)) == PUBLIC
    # No List or string helpers, Decimal calls or allocation of policy objects.
    imports = set(re.findall(r'declare [^@]+@([^ (]+)\(', ir))
    allowed = {'nx_string_storage', 'calloc', 'realloc', 'free',
               'tracked_calloc', 'tracked_realloc', 'tracked_free'}
    assert all(name.startswith('llvm.') or name in allowed for name in imports), imports
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    parser.add_argument('work', type=Path)
    parser.add_argument('compiler', type=Path)
    parser.add_argument('standard', type=Path)
    args = parser.parse_args()
    storage(args.sdk.resolve(), args.work.resolve(), compiler=args.compiler.resolve(),
            standard=args.standard.resolve())
