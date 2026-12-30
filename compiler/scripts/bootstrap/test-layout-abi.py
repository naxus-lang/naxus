"""Compare compiler layouts to LLVM's own GEPs, including array element spacing."""
from pathlib import Path
import os
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[3]
SDK = Path(sys.argv[1]).resolve()
CLI = SDK / 'bin/naxus'
ROWS = {
    'Scalars': dict(a='u8', b='boolean', c='u32', d='i32', e='f32', f='int',
                    g='i64', h='u64', i='double', j='string', k='decimal'),
    'Mixed': dict(head='u8', names='List<string>', tail='u8'),
    'Cell': dict(value='u64', flag='u8'),
    'Outer': dict(prefix='u8', first='Cell', second='Cell', tail='u8'),
    'Owner': dict(tag='u8', child='Mixed', end='u8'),
    'Collection': dict(tag='u8', cells='List<Cell>', groups='List<Mixed>', tail='u8'),
    'Bytes': dict(tag='boolean', data='Array<u8, 13>', count='int'),
    'Zero': dict(data='Array<u8, 0>'),
    **{f'Vector{n}': dict(x='f32', y='f32', z='f32') for n in (8, 16, 32, 64)},
    'Aligned': dict(head='u8', child='Vector32', tail='u8'),
}


def run(work, *args, source=None):
    p = subprocess.run(args, cwd=work, input=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env=dict(os.environ, NAXUS_SDK=str(SDK)), text=True, timeout=180)
    assert not p.returncode, (args, p.returncode, p.stdout, p.stderr)
    return p.stdout


def program(work):
    (work / 'naxus.toml').write_text('name="abi"\nversion="1"\nentry="main.nx"\n')
    imports, body = [], []
    for row, fields in ROWS.items():
        imports.append(f"import {{ {row} }} from './{row}.nx';")
        header = ''.join(f"import {{ {item} }} from './{item}.nx';\n" for item in ROWS
                         if item in fields.values() or f'List<{item}>' in fields.values())
        if row.startswith('Vector'):
            header = "import { Align } from '@naxus/memory/align';\n@Align(" + row[6:] + ")\n"
        data = ' '.join(f'{name}: {kind};' for name, kind in fields.items())
        (work / f'{row}.nx').write_text(header + 'struct ' + row + ' { ' + data + ' }\n')
        body.extend([f'sizeOf<{row}>()', f'alignOf<{row}>()'])
        body.extend(f'offsetOf<{row}>("{key}")' for key in fields)
    for kind in ('string', 'List<string>', 'List<Cell>', 'List<Mixed>',
                 'Map<string, int>', 'Map<string, string>', 'Slice<int>', 'Slice<u8>',
                 'Array<u8, 0>', 'Array<u32, 3>', 'Array<int, 2>', 'Array<i32, 2>', 'Array<i64, 2>', 'Slice<i64>'):
        body.extend([f'sizeOf<{kind}>()', f'alignOf<{kind}>()'])
    logs = '\n'.join(f'console.log({query});' for query in body)
    (work / 'main.nx').write_text('\n'.join(imports) + '\nclass App { run() {\n' + logs + '\nreturn 0.0; } }\n')


def inspect(work, binary):
    lines = iter(run(work, binary, 'layout', 'main.nx').splitlines())
    layout = []
    for row, fields in ROWS.items():
        line = next(lines)
        head = re.fullmatch(row + r' size=(\d+) align=(\d+) stride=(\d+)', line)
        assert head, (row, line)
        layout.extend(map(int, head.groups()))
        for name in fields:
            line = next(lines)
            assert line.startswith(f'  {name} @ '), (row, name, line)
            layout.append(int(line.split()[-1]))
    assert not list(lines)
    return layout


def llvm(work, definitions, flags, rows=ROWS):
    # Ask LLVM to fold offsets from the actual generated row declarations.
    # Array GEP goes to the second element, independent of sizeOf<T>().
    paths = []
    for row, fields in rows.items():
        ty = '%row.' + row
        paths.extend([ty + ', ptr null, i32 1',
                      '{ i8, ' + ty + ' }, ptr null, i32 0, i32 1',
                      '[2 x ' + ty + '], ptr null, i32 0, i32 1'])
        paths.extend(ty + ', ptr null, i32 0, i32 ' + str(i) for i in range(len(fields)))
    ir = definitions + '\n' + '\n'.join(
        f'define i64 @q{i}() {{ ret i64 ptrtoint (ptr getelementptr ({path}) to i64) }}'
        for i, path in enumerate(paths))
    folded = run(work, 'clang', *flags, '-x', 'ir', '-O2', '-S', '-emit-llvm', '-', '-o', '-', source=ir)
    values = list(map(int, re.findall(r'\bret i64 (\d+)', folded)))
    assert len(values) == len(paths), folded
    return values


def narrow_compiler(top):
    # Same Naxus analysis and display, with the target inputs of i386 Linux.
    # No cross-link or target execution is required.
    for name in ('compiler', 'tooling'):
        shutil.copytree(ROOT / name / 'src', top / name / 'src')
        shutil.copy(ROOT / name / 'naxus.toml', top / name)
    (top / 'naxus.workspace.toml').write_text('[packages]\ncompiler="compiler"\ntooling="tooling"\n')
    file = top / 'compiler/src/semantic/layout/value-layout.nx'
    text = file.read_text()
    for query in ('sizeOf<string>()', 'alignOf<string>()', 'alignOf<u64>()'):
        assert text.count(query) == 1
        text = text.replace(query, '4')
    file.write_text(text)
    run(top, SDK / 'bin/naxus-compiler', 'build', top / 'compiler/src/main.nx', SDK, top / 'probe')
    return top / 'probe/naxus'


def test(work):
    program(work)
    run(work, CLI, 'check', 'main.nx')
    native = inspect(work, CLI)
    run(work, CLI, 'compile', 'main.nx', '-o', work / 'main.ll')
    ir = run(work, 'opt', '-S', '-passes=verify', 'main.ll', '-o', '-')
    definitions = '\n'.join(line for line in ir.splitlines() if line.startswith('%row.') and ' = type ' in line)
    assert '%row.Scalars = type { i8, i1, i32, i32, float, i32, i64, i64, double, ptr, ptr }' in definitions, definitions
    assert '%row.Mixed = type { i8, ptr, i8 }' in definitions, definitions
    assert '%row.Owner = type { i8, %row.Mixed, i8 }' in definitions, definitions
    assert '%row.Collection = type { i8, ptr, ptr, i8 }' in definitions, definitions
    assert '%row.Zero = type { [0 x i8], i8 }' in definitions, definitions
    host = llvm(work, definitions, [])
    assert native == host, (native, host)
    expected, start = [], 0
    for row, fields in ROWS.items():
        end = start + 3 + len(fields)
        expected.extend(host[start:start+2] + host[start+3:end])
        start = end
    # The self-hosted SDK uses int = i32. Pointers follow the host.
    ptr = struct.calcsize('P')
    expected.extend([ptr, ptr] * 6 + [16, 8] * 2 + [0, 1, 12, 4, 8, 4, 8, 4, 16, 8, 16, 8])
    for mode, flags in [('debug', []), ('release', ['--release'])]:
        run(work, CLI, 'build', *flags)
        result = list(map(int, run(work, work / 'out' / mode / 'abi').split()))
        assert result == expected, (mode, result, expected)
    # Exercise actual aligned List element stores and loads as well as the
    # pointer stored in Mixed. Generic Box embeds the aligned Vector.
    run(work, SDK / 'bin/naxus-compiler', 'build', ROOT / 'compiler/examples/layout/main.nx',
        SDK, work / 'example', '--release')
    assert run(work, work / 'example/naxus').split() == '48 16 16 32 12 32 16 16 19 3 1'.split()
    narrow = inspect(work, narrow_compiler(work / 'narrow'))
    target = llvm(work, definitions, ['-target', 'i386-unknown-linux-gnu'])
    assert narrow == target and narrow != native, (narrow, target)
    for ty, error in [('Map<string, Missing>', 'unsupported map value'),
                      ('List<Missing>', 'invalid list element'),
                      ('Array<string, 3>', 'invalid array type')]:
        for op in ('sizeOf', 'alignOf'):
            (work / 'main.nx').write_text(
                f'class App {{ run() {{ console.log({op}<{ty}>()); return 0.0; }} }}\n')
            check = subprocess.run([CLI, 'check', 'main.nx'], cwd=work, text=True,
                                   capture_output=True, timeout=30, env=dict(os.environ, NAXUS_SDK=str(SDK)))
            assert check.returncode == 1 and error in check.stdout + check.stderr, check
    print(f'{len(ROWS)} rows, {len(native)} values per ABI, native Debug/Release and i386 LLVM layouts passed')


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        test(Path(folder))
