"""Build one ABI-compatible test object. Never edit an installed SDK."""
from pathlib import Path
import re
import subprocess

from decimal_storage import PUBLIC, storage
from llvm_object import native_ir

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).with_name('fixtures') / 'decimal'
EXPORTS = ('naxus_decimal_read', 'naxus_decimal_try_cmp', 'naxus_decimal_calc')


def candidate(compiler, packages, work):
    path = work / 'decimal.ll'
    subprocess.run([compiler, 'compile', FIXTURE / 'main.nx', packages, path],
                   cwd=work, check=True, timeout=45)
    ir = path.read_text()
    assert 'naxus_decimal_' not in ir and '@nx.decimal.' not in ir
    assert ir.count('define i32 @main(') == 1
    assert '%row.DecimalQuotient = type { ptr, i32 }' in ir
    compare = ir.split('define internal i32 @DecimalDigits.compare$')[1].split('define ')[0]
    # A null hidden failure pointer is valid only in an infallible leaf.
    assert set(re.findall(r'call [^ ]+ @([^ (]+)', compare)) <= {
        'naxus_string_code_point_at', 'llvm.trap'}
    assert not re.search('label %(oom|bounds|propagate)\\b', compare.split('propagate:')[0])
    bridge = (FIXTURE / 'member.ll').read_text()
    for signature in re.findall(r'call ([^ ]+ @(?:App|DecimalDigits)\.[^(]+\()', bridge):
        assert ir.count('define internal ' + signature) == 1, signature
    path.write_text(ir.replace('define i32 @main(', 'define internal i32 @main(') + '\n' + bridge)
    return path


def exports(binary):
    names = subprocess.check_output(['nm', '-gUj', binary], text=True).splitlines()
    for symbol in EXPORTS:
        assert names.count('_' + symbol) == 1, (binary, symbol)


def archive(sdk, work):
    """No Decimal import from text or JSON. Use the real SDK objects for both tests."""
    for suffix, level in (('_debug', '-O0'), ('', '-O2')):
        core = sdk / 'lib' / f'libnaxus_core{suffix}.a'
        names = subprocess.check_output(['ar', 't', core], text=True).splitlines()
        for unit in ('rt_native.o', 'json.o', 'json_decimal.o', 'decimal.o'):
            assert names.count(unit) == 1, names
            obj = work / unit
            obj.write_bytes(subprocess.check_output(['ar', 'p', core, unit]))
            imports = subprocess.check_output(['nm', '-uj', obj], text=True)
            if unit == 'decimal.o':
                symbols = subprocess.check_output(['nm', '-gUj', obj], text=True)
                assert sorted(symbols.splitlines()) == sorted('_' + n for n in PUBLIC), symbols
                assert '_nx_string_storage' in imports and '_snprintf' not in imports
                assert '_naxus_decimal_' not in imports and '_naxus_list_' not in imports
            elif unit == 'json_decimal.o':
                assert '_naxus_decimal_parse' in imports
            else:
                assert '_naxus_decimal_' not in imports
        exe = work / 'json-test'
        subprocess.run(['/usr/bin/clang', level, '-I', sdk / 'runtime', FIXTURE / 'json.c',
                        core, '-o', exe], check=True)
        subprocess.run([exe], check=True, timeout=15)
        print(level, 'checked decimal.o and JSON ownership OK', flush=True)


def track(sdk, work, cases):
    import os
    from instrument import instrument
    compiler = sdk / 'bin/naxus-compiler'
    packages = sdk / 'packages'
    trial = candidate(compiler, packages, work)
    instrument(trial)
    private = storage(sdk, work / 'storage', tracked=True)
    app = work / 'main.nx'
    runs = []
    for i, (source, output, status) in enumerate(cases):
        app.write_text(source)
        ir = work / f'app-{i}.ll'
        subprocess.run([compiler, 'compile', app, packages, ir], check=True, cwd=work)
        instrument(ir)
        runs.append((ir, output, status))
    env = os.environ.copy()
    env.pop('NX_FAIL_AT', None)
    for opt in ('-O0', '-O2'):
        cmd = ['xcrun', 'clang', '-Wno-override-module', opt, '-fsanitize=address,undefined']
        track = ['-DNX_ALLOC_PROFILE', '-include', 'scripts/track-alloc.h']

        def build(source, name, *flags):
            obj = work / f'{name}.o'
            subprocess.run([*cmd, *flags, '-c', source, '-o', obj], check=True, cwd=ROOT)
            return obj

        counter = build('scripts/track-alloc.c', 'counter', *track)
        lists = build('runtime/naxus_list.c', 'lists', *track)
        member = build(trial, 'member')
        exports(member)
        optimized = build(native_ir(private), 'storage')
        exports(optimized)
        for kind, flags in (('current', []), ('storage', ['-DNX_SPLIT_DECIMAL']),
                            ('trial', ['-DNX_DECIMAL_MEMBER'])):
            runtime = build('runtime/naxus_rt.c', 'runtime', *track, *flags)
            objects = [runtime, counter]
            if kind == 'trial':
                objects.extend((lists, member))
            if kind == 'storage':
                objects.append(optimized)
            for i, (ir, output, status) in enumerate(runs):
                exe = work / 'tracked'
                subprocess.run([*cmd, ir, *objects, '-o', exe], check=True, cwd=ROOT)
                result = subprocess.run([exe], env=env, text=True, capture_output=True, timeout=30)
                assert (result.stdout, result.returncode) == (output, status), (kind, opt, i, result)
                assert re.fullmatch(r'allocations=\d+ bytes=\d+ peak=\d+ remaining=0 live=0\n',
                                    result.stderr), (kind, opt, i, result.stderr)
                print(kind, opt, i, result.stderr.strip(), flush=True)
                # Exercise every allocation of the mixed expression,
                # including quotient growth, and the integer/round path.
                if i in (0, 2):
                    count = int(re.search(r'allocations=(\d+)', result.stderr)[1])
                    assert count > 0
                    for n in range(1, count + 1):
                        failure = subprocess.run([exe], env={**env, 'NX_FAIL_AT': str(n)},
                                                 text=True, capture_output=True, timeout=15)
                        assert failure.returncode == 1 and 'OutOfMemoryError' in (
                            failure.stdout + failure.stderr), (kind, opt, n, failure)
                        assert failure.stderr.endswith('remaining=0 live=0\n'), (kind, opt, n, failure)
