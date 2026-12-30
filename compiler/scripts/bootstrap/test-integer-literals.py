"""Integer semantics through the Native SDK and private JS comparison driver."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
KINDS = {"i32": (-2**31, 2**31-1), "int": (-2**31, 2**31-1),
         "i64": (-2**63, 2**63-1), "u64": (0, 2**64-1),
         "u32": (0, 2**32-1), "u8": (0, 255)}
POINTS = sorted({0, -1, 255, 256, *(sign * (2**k + d)
                for k in (31, 32, 63, 64) for d in (-1, 0, 1) for sign in (-1, 1))})
PROFILES = (('debug', ()), ('release', ('--release',)))


def invoke(work, *args, ok=True):
    result = subprocess.run(args, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, timeout=30)
    assert result.returncode == (0 if ok else 1), (args, result.returncode, result.stdout)
    return result.stdout


def verify(sdk, work, target):
    cli = sdk / 'bin/naxus'
    work.mkdir()
    directive = 'target="js"\n' if target == 'js' else ''
    (work/'naxus.toml').write_text('name="ints"\nversion="1"\nentry="main.nx"\n' + directive)
    (work/'width.nx').write_text("""class Width {
      signed(n: i64): i64 { return n; }
      pick(n: int): int { return 32; }
      pick(n: i64): int { return 64; }
      wide(n: u64): u64 { return n; }
      small(n: i32): i32 { return n; }
      small(n: string): int { return 9; }
      pair(s: string, n: u32): u32 { return n; }
      mix(a: i32, b: u64): u64 { return b; }
      last(): i32 { return -0x80000000; }
    }""")
    main = work/'main.nx'

    def program(body, imports=''):
        main.write_text(imports + "import { Width } from './width.nx';\nclass App { "
                        "constructor(private width: Width) {} run() {\n" + body + "\nreturn 0.0; } }\n")

    def outputs():
        return {p: p.read_bytes() for p in (work/'out').rglob('*') if p.is_file()}

    def rejected(message, location=None):
        before = outputs()
        checked = invoke(work, cli, 'check', ok=False)
        assert message in checked and 'NX2603' not in checked, (main.read_text(), checked)
        if location:
            line, column = location
            assert checked.splitlines() == [str(main), str(line), str(column), message], (main.read_text(), checked)
        for _, flags in PROFILES:
            diagnostic = invoke(work, cli, 'build', *flags, ok=False)
            assert diagnostic == checked, (main.read_text(), checked, diagnostic)
            assert outputs() == before, (main.read_text(), flags)

    def reject(body, message):
        program(body)
        rejected(message)

    def outside(body, n, text, ty):
        program(body)
        kind = 'int' if ty == 'i32' else ty
        reason = ('integer literal exceeds u64 magnitude' if abs(n) >= 2**64 else
                  f'integer literal out of range for {kind}')
        rejected(reason, (3, body.index(text) + 1))

    def execute(body, expected, imports=''):
        program(body, imports)
        invoke(work, cli, 'check')
        for profile, flags in PROFILES:
            invoke(work, cli, 'build', *flags)
            dest = work/'out'/profile
            command = [dest/'ints'] if target == 'native' else ['node', dest/'main.mjs']
            actual = invoke(work, *command)
            assert actual.splitlines() == list(map(str, expected)), (profile, body, expected, actual)

    # Keep the differential survey input intact, including its original location.
    main.write_text('class App { run() { return double(9223372036854775808); } }')
    rejected('integer literal out of range for int', (1, 35))
    assert not outputs()

    valid = []
    results = []
    errors = 0
    for ty, (lo, hi) in KINDS.items():
        for n in POINTS:
            for fmt in (str, hex, bin):
                text = fmt(n)
                if lo <= n <= hi:
                    name = f'n{len(results)}'
                    valid.append(f'let {name}: {ty} = {text}; console.log({name});')
                    results.append(n)
                else:
                    outside(f'let bad: {ty} = {text};', n, text, ty)
                    errors += 1
    execute('\n'.join(valid), results)
    for fmt in (str, hex, bin):
        for n in (2**31, 2**31+1, -2**31-1, 2**63, 2**63+1, 2**64-1, 2**64, 2**64+1, -2**63-1):
            outside(f'console.log({fmt(n)});', n, fmt(n), 'int')
        top = fmt(2**64-1)
        low = fmt(-2**31)
        huge = fmt(2**64)
        outside(f'console.log(u64({huge}));', 2**64, huge, 'u64')
        outside(f'console.log(this.width.wide({huge}));', 2**64, huge, 'u64')
        outside(f'let x={huge}; this.width.wide(x);', 2**64, huge, 'u64')
        outside(f'console.log(i32({fmt(2**31)}));', 2**31, fmt(2**31), 'i32')
        outside(f'console.log(this.width.small({fmt(2**31)}));', 2**31, fmt(2**31), 'i32')
        outside(f'let x={top}; this.width.small(x);', 2**64-1, top, 'i32')
        high = fmt(2**63)
        execute(f"""let x={top}; let y=x; console.log(this.width.wide(y));
          console.log(this.width.wide({top})); console.log(u64({top}));
          let a={low}; console.log(this.width.small(a)); console.log(this.width.small({low}));
          console.log(this.width.pair("s", {fmt(2**32-1)})); console.log(this.width.last());
          console.log(i64({fmt(-2**63)})); console.log(00007);
          let signedId = {fmt(2**31)};
          console.log(this.width.signed(signedId), this.width.signed({fmt(2**63-1)}), i64({fmt(2**31)}));
          let z={high}; console.log(this.width.wide(z), this.width.wide({high}), u64({high}));
          console.log(double(u64({high})) > 0.0);""",
                [2**64-1]*3 + [-2**31]*2 + [2**32-1, -2**31, -2**63, 7,
                 2**31, 2**63-1, 2**31] + [2**63]*3 + [1])
    width = work / 'width.nx'
    base = width.read_text()
    width.write_text(base.replace('pick(n: i64)', 'pick(n: i32)'))
    reject('let n: i32=1; console.log(this.width.pick(n));', 'が重複しています')
    # Both declarations are distinct on either side of the int migration.
    # A cast on the result must not change the width of the multiplication.
    width.write_text(base.replace('pick(n: int)', 'pick(n: i32)'))
    execute("""let count: int = 50000;
        let product = count * count;
        let wide = i64(count) * i64(count);
        console.log(this.width.pick(product), product, i64(count * count));
        console.log(this.width.pick(wide), wide, u64(product));""",
        [32, -1794967296, -1794967296, 64, 2500000000, 2**64 - 1794967296])
    width.write_text(base)
    reject('let n=2147483648; console.log(this.width.pick(n));', 'integer literal out of range for int')
    execute('console.log(this.width.pick(1), this.width.pick(i64(1)));', [32, 64])
    reject('let n=1; this.width.small(n); this.width.wide(n);', '型')
    reject('let n=1; this.width.wide(n); this.width.small(n);', 'overload')
    reject('let n=1; this.width.mix(n, n);', 'conflicting integer argument types')
    reject('let n: int=1; this.width.wide(n);', '型')
    reject('let n: i32=1; let other: i64=n;', '型注釈 i64 と式の型 int が一致しません')
    reject('let n: u64=-1;', 'integer literal')
    reject('let n = 18446744073709551615;', 'integer literal')
    execute("""let word: u32=0xffffffff; let a: i32=2147483647; let b: u8=255;
        console.log(word * word, a * a, a + 1, b + 1, u64(-1), i64(a), i32(word));
        let id = 0xffffffffffffffff; console.log(id); console.log(this.width.wide(id)+1);
        let n = 2147483647; let later = n + 1; console.log(this.width.small(later));
        console.log(1 + this.width.small(2147483647));""",
            [1, 1, -2**31, 0, 2**64-1, 2**31-1, -1, 2**64-1, 0, -2**31, -2**31])
    execute("""let a: int = 2147483647; let b: i32 = a;
        let x: i64 = 1 << 40; let y = 2147483647 * 2147483647;
        let z: i64 = 9223372036854775807;
        console.log(this.width.pick(b), this.width.pick(x), x, this.width.signed(y));
        console.log(a + 1, a * a, -a / 3, -a % 3, z + 1, z * z, z / 3);
        console.log(int(x), i64(b), u64(-1), int(z));""",
        [32, 64, 1 << 40, (2**31-1)**2, -2**31, 1, -715827882, -1,
         -2**63, 1, (2**63-1)//3, 0, 2**31-1, 2**64-1, -1])
    reject('let n = 1 << 32;', 'shift count')
    reject('let n: i32 = 1 << 32;', 'shift count')
    reject('let a = 1 << 8; let n: u8 = a;', 'shift count')
    reject('let n = 1 << u64(0xffffffffffffffff);', 'shift count')
    execute("""let high: u64 = 0xffffffffffffffff; let x: i32 = -41;
        let w: u32 = 0xffffffff; let b: u8 = 1 << 7;
        console.log(high / 2, high % 2, high >> 63, x / 5, x % 5, x >> 1);
        console.log(w / 2, w >> 1, w << 1, b, b << 1);""",
            [2**63-1, 1, 1, -8, -1, -21, 2**31-1, 2**31-1, 2**32-2, 128, 0])
    execute("""let n = 2; n = n + 4; console.log(this.width.wide(n));
        let signed: i32 = -1; let fixed: u64 = 0xffffffffffffffff;
        console.log(u64(signed), i32(fixed), i64(fixed), i64(2147483648));
        let bound: i32 = -2147483648; console.log(-bound);""",
            [6, 2**64-1, -1, -1, 2**31, -2**31])
    if target == 'js':
        execute('let x: int=2147483647; console.log(x*x, x+1);', [1, -2**31])
        code = (work / 'out/release/main.mjs').read_text()
        assert 'Math.imul(' in code and '2147483647n' not in code, code
        execute('let id: i64=9007199254740993; console.log(id*id);', [18014398509481985])
        code = (work / 'out/release/main.mjs').read_text()
        assert '9007199254740993n' in code and 'BigInt.asIntN(64,' in code, code
    if target == 'native':
        # A mixed enum carries a 64-bit tag even if the first payload field is int.
        (work/'reading.nx').write_text('struct Reading { n: int; id: i64; }')
        (work/'choice.nx').write_text("import { Reading } from './reading.nx'; enum Choice { End; Data(Reading); }")
        execute("""let sample = Choice.Data(new Reading { n: -2147483648, id: 9007199254740993 });
            match (sample) {
              .End => { console.log("unexpected"); }
              .Data(row) => { console.log(row.n, row.id); }
            }
            let empty = Choice.End;
            match (empty) {
              .End => { console.log("end"); }
              .Data(row) => { console.log(row.n); }
            }""", [-2**31, 9007199254740993, 'end'],
            "import { Choice } from './choice.nx'; import { Reading } from './reading.nx';\n")
        execute("""let m = new Map<string, i64> {};
            m.set("high", 9007199254740993);
            let n = new Map<string, i32> {}; n.set("min", -2147483648);
            let data = new List<i64> {}; data.add(-9223372036854775808);
            console.log(m["high"], n["min"], data[0]);""",
            [9007199254740993, -2**31, -2**63])
        execute("""let words = new Array<i32, 2> {}; words[1] = 37;
            let ids = new Array<i64, 2> {}; ids[1] = 9007199254740993;
            let values = new List<i32> {}; values.add(words[1]);
            let longs = new List<i64> {}; longs.add(ids[1]);
            console.log(values[0], longs[0], sizeOf<Array<int, 2>>(), sizeOf<Array<i64, 2>>());
            let view = ids.slice(0, 2); console.log(view[1]);""",
            [37, 9007199254740993, 8, 16, 9007199254740993])
        execute('let a = new Array<u8, 0x10> {}; console.log(a.length(), sizeOf<Array<u32, 0b10>>());', [16, 8])
        execute('let a = [u8(1), 2, 0xff, 0b11]; console.log(int(a[0]), int(a[1]), int(a[2]), int(a[3]));',
                [1, 2, 255, 3])
        reject('let a = [u8(1), 256];', 'integer literal out of range for u8')
    reject('let a = new Array<u8, 0x10001> {};', 'array')
    reject('let a = new Array<u8, 18446744073709551616> {};', 'integer literal')
    print(target, len(valid), 'valid,', errors, 'out-of-range plus inference and conversions passed')


def error_offsets(sdk, root):
    # Both offsets share a 64-bit exception slot. Signedness is determined
    # by the checked field, even when the handler prints a literal prefix.
    for kind, offset, phase, label in (('int', -2**31, True, 'parse'),
                                       ('u64', 2**64-1, False, 'syntax error at')):
        work = root / ('offset-' + kind)
        work.mkdir()
        (work / 'naxus.toml').write_text('name="position"\nversion="1"\nentry="main.nx"\n')
        fields = 'phase: string; ' if phase else ''
        prefix = 'phase: "parse", ' if phase else ''
        (work / 'syntax-error.nx').write_text('struct SyntaxError { ' + fields + 'offset: ' + kind + '; }')
        handler = (ROOT / 'examples/compiler-mini/errors.nx').read_text()
        if phase:
            handler = handler.replace('"syntax error at"', 'e.phase')
        (work / 'errors.nx').write_text(handler)
        (work / 'parser.nx').write_text(f"""import {{ SyntaxError }} from './syntax-error.nx';
class Parser {{
  fail(n: {kind}): int {{
    if (n != 0) {{ throw new SyntaxError {{ {prefix}offset: n }}; }}
    return 0;
  }}
}}""")
        (work / 'main.nx').write_text(f"""import {{ UseInterceptor }} from '@naxus/di/use-interceptor';
import {{ Errors }} from './errors.nx';
import {{ Parser }} from './parser.nx';
class App {{
  constructor(private parser: Parser, private errors: Errors) {{}}
  @UseInterceptor(Errors)
  run() {{ return double(this.parser.fail({offset})); }}
}}""")
        for profile, flags in PROFILES:
            invoke(work, sdk / 'bin/naxus', 'build', *flags)
            output = invoke(work, work / 'out' / profile / 'position', ok=False)
            assert output.splitlines() == [label, str(offset)], (kind, profile, output)
    print('Native signed and unsigned exception offsets passed')


def template_operands(sdk, work):
    cli = sdk/'bin/naxus'
    views = work/'views'
    shutil.copytree(ROOT/'examples/store', views, ignore=shutil.ignore_patterns('.naxus', 'out'))
    page = views/'features/search/search.html'
    original = page.read_text()
    component = page.with_name('search-component.nx')
    component.write_text(component.read_text().replace('  onInit()',
        '  handle(n: u64): void { console.log(n); }\n  onInit()'))
    for fmt in (str, hex, bin):
        page.write_text('<button (click)="handle(' + fmt(2**64-1) + ')">go</button>\n' + original)
        invoke(views, cli, 'build', '--release')
        assert '18446744073709551615n' in (views/'out/release/main.mjs').read_text()
        page.write_text('<p>{{ ' + fmt(-2**31) + ' }}</p>\n' + original)
        invoke(views, cli, 'build', '--release')
        js = (views/'out/release/main.mjs').read_text()
        assert '-2147483648' in js
        page.write_text('<p>{{ ' + fmt(2**31) + ' }}</p>\n' + original)
        for command in ('check', 'build'):
            result = invoke(views, cli, command, ok=False)
            assert 'integer literal' in result and 'search.html' in result, result

    print('template operands passed')


def constant_fields(sdk, work):
    cli = sdk/'bin/naxus'
    const = work/'constants'
    const.mkdir()
    (const/'naxus.toml').write_text('name="fold"\nversion="1"\nentry="main.nx"\n')
    (const/'main.nx').write_text("""import { Tables } from './tables.nx';
class App { run() { console.log(Tables.users.id._brand); return 0.0; } }""")
    tables = (ROOT/'examples/pg/schema/tables.nx').read_text().replace('@naxus/orm/', './')
    (const/'tables.nx').write_text(tables)
    orm = ROOT/'packages/@naxus/orm'
    for name in ('column-def', 'column-defs', 'column', 'pg-table'):
        shutil.copy(orm/(name+'.nx'), const)
    factory = (orm/'schema.nx').read_text()
    for fmt in (str, hex, bin):
        path = const/'schema.nx'
        path.write_text(factory.replace('_brand: index', '_brand: '+fmt(-2**31)))
        assert invoke(const, cli, 'run').strip() == str(-2**31)
        path.write_text(factory.replace('_brand: index', '_brand: '+fmt(2**31)))
        assert 'invalid namespace constant' in invoke(const, cli, 'check', ok=False)
    # A generic result may spell the same argument int or i32 on either side.
    for result, init in (('i32', 'int'), ('int', 'i32'), ('i64', 'i64')):
        path.write_text(factory.replace('integer(): ColumnDef<int>', f'integer(): ColumnDef<{result}>')
                               .replace('new ColumnDef<int>', f'new ColumnDef<{init}>'))
        assert invoke(const, cli, 'run').strip() == '0'
    path.write_text(factory.replace('new ColumnDef<int>', 'new ColumnDef<i64>'))
    assert 'invalid namespace constant' in invoke(const, cli, 'check', ok=False)
    column = const/'column.nx'
    column.write_text(column.read_text().replace('_brand: int', '_brand: i64'))
    for fmt in (str, hex, bin):
        path.write_text(factory.replace('_brand: index', '_brand: '+fmt(-2**63)))
        assert invoke(const, cli, 'run').strip() == str(-2**63)
        path.write_text(factory.replace('_brand: index', '_brand: '+fmt(2**63)))
        assert 'invalid namespace constant' in invoke(const, cli, 'check', ok=False)
    column.write_text(column.read_text().replace('_brand: i64', '_brand: u64'))
    for fmt in (str, hex, bin):
        path.write_text(factory.replace('_brand: index', '_brand: '+fmt(2**64-1)))
        assert invoke(const, cli, 'run').strip() == str(2**64-1)
        path.write_text(factory.replace('_brand: index', '_brand: '+fmt(2**64)))
        assert 'invalid namespace constant' in invoke(const, cli, 'check', ok=False)
    print('constant fields passed')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Enable assertions')
    if len(sys.argv) not in (2, 3):
        raise SystemExit('usage: test-integer-literals.py SDK [COMPARISON_SDK]')
    # Each CLI must resolve its own SDK, even in a shell with an installed SDK.
    os.environ.pop('NAXUS_SDK', None)
    sdk = Path(sys.argv[1]).resolve()
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        constant_fields(sdk, root)
        error_offsets(sdk, root)
        verify(sdk, root/'native', 'native')
        if len(sys.argv) == 3:
            comparison = Path(sys.argv[2]).resolve()
        else:
            comparison = root/'comparison'
            runpy.run_path(str(Path(__file__).with_name('build-comparison.py')))['build'](sdk, comparison)
        template_operands(comparison, root)
        verify(comparison, root/'js', 'js')
