"""Regression tests for the installed layout command, including exit status."""
from ctypes import alignment, c_int32, c_int64, c_void_p, sizeof
from pathlib import Path
import os
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

SDK = Path(sys.argv[1]).resolve()
CLI = SDK / 'bin/naxus'
ABI = runpy.run_path(str(Path(__file__).with_name('test-layout-abi.py')))
IMPORT = "import { Group } from './group.nx';\n"


def project(work, fields, source):
    work.mkdir()
    (work / 'naxus.toml').write_text('name="demo"\nversion="1.0.0"\ntype="application"\nentry="main.nx"\n')
    (work / 'group.nx').write_text('struct Group { ' + fields + ' }\n')
    (work / 'main.nx').write_text(IMPORT + source + '\n')


def display(work):
    for args in [('check', 'main.nx'), ('build', '--release')]:
        ABI['run'](work, CLI, *args)
    return ABI['run'](work, CLI, 'layout', 'main.nx')


def minimal(root):
    # Keep the app's source unchanged between check, build and layout.
    for name, kind, value, storage in [
        ('list', 'List<string>', 'new List<string> {}', c_void_p),
        ('int', 'int', '1', c_int32),
        ('i32', 'i32', '1', c_int32),
        ('i64', 'i64', '4294967296', c_int64),
        ('string', 'string', '"sample"', c_void_p),
    ]:
        work = root / name
        project(work, f'names: {kind};',
                'class App { run() { let row = new Group { names: ' + value + ' }; return 0.0; } }')
        text = display(work)
        size = sizeof(storage)
        expected = f'Group size={size} align={alignment(storage)} stride={size}\n  names @ 0\n'
        assert text == expected, (kind, text, expected)
        print(kind, 'check, Release build, layout OK', text.strip())


def aggregates(work):
    rows = {'Group': ('head', 'names', 'tail'), 'Aligned': ('flag', 'value'),
            'Outer': ('prefix', 'inner', 'vector', 'end')}
    imports = "import { Aligned } from './aligned.nx';\n"
    queries = []
    for row, names in rows.items():
        queries.extend([f'sizeOf<{row}>()', f'alignOf<{row}>()'])
        queries.extend(f'offsetOf<{row}>("{name}")' for name in names)
    body = '\n'.join(f'console.log({query});' for query in queries)
    project(work, 'head: u8; names: List<string>; tail: u8;',
            imports + "import { Outer } from './outer.nx';\nclass App { run() {\n" + body + '\nreturn 0.0; } }')
    (work / 'aligned.nx').write_text("import { Align } from '@naxus/memory/align';\n"
                                     "@Align(16)\nstruct Aligned { flag: u8; value: int; }\n")
    (work / 'outer.nx').write_text(IMPORT + imports +
                                   'struct Outer { prefix: u8; inner: Group; vector: Aligned; end: u8; }\n')
    text = display(work)
    run = ABI['run']
    values = iter(map(int, run(work, work / 'out/release/demo').split()))
    run(work, CLI, 'compile', 'main.nx', '-o', work / 'main.ll')
    ir = run(work, 'opt', '-S', '-passes=verify', 'main.ll', '-o', '-')
    definitions = '\n'.join(line for line in ir.splitlines() if line.startswith('%row.') and ' = type ' in line)
    # Sizes and field positions come from the running program. Element
    # spacing is a separate LLVM GEP into a two-element array of each row.
    measured = iter(ABI['llvm'](work, definitions, [], rows))
    expected = []
    for row, names in rows.items():
        size, align = next(values), next(values)
        assert (size, align) == (next(measured), next(measured))
        stride = next(measured)
        assert size == stride
        expected.append(f'{row} size={size} align={align} stride={stride}')
        for name in names:
            offset = next(values)
            assert offset == next(measured)
            expected.append(f'  {name} @ {offset}')
    assert not list(values) and not list(measured)
    assert text == '\n'.join(expected) + '\n', (text, expected)
    print(text.strip())


def unsupported(root):
    for name, kind, reason in [('unknown', 'Missing', 'no supported native storage'),
                               ('array', 'Array<i32, 3>', 'unsupported field type')]:
        work = root / name
        project(work, f'names: {kind};', 'class App { run() { return 0.0; } }')
        p = subprocess.run([CLI, 'layout', 'main.nx'], cwd=work, env=dict(os.environ, NAXUS_SDK=str(SDK)),
                           text=True, timeout=30, capture_output=True)
        output = p.stdout + p.stderr
        assert p.returncode == 1 and 'Group size=' not in output, p
        assert all(part in output for part in ('Group.names', kind, reason)), p
        print('exit 1', output.strip())


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('assertions required')
    with TemporaryDirectory() as folder:
        root = Path(folder)
        minimal(root)
        aggregates(root / 'aggregates')
        unsupported(root)
