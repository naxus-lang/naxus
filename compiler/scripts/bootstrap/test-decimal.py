"""Run the same exact (ASCII, status) contract against both SDK targets."""
from pathlib import Path
import argparse
import runpy
import shutil
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / 'examples/decimal'
MODES = ('HalfUp', 'HalfEven', 'Down', 'Up', 'Floor', 'Ceiling', 'HalfDown')


def vectors():
    # Expected answers are independent of the implementation and its mode IDs.
    yield '00012.3400m', '12.34'
    yield 'decimal("+00012.3400")', '12.34'
    yield 'decimal("-000.0000")', '0'
    yield 'decimal(i64(-9223372036854775808))', '-9223372036854775808'
    yield 'decimal(i64(9223372036854775807))', '9223372036854775807'
    yield 'decimal(-2147483648)', '-2147483648'
    yield '0.1m + 0.2m', '0.3'
    yield 'decimal("120000") + 0m', '120000'
    yield 'decimal("-000.0100")', '-0.01'
    yield '(-999999999.99m) - 0.01m', '-1000000000'
    yield '1m + 0.00000000000001m', '1.00000000000001'
    yield '(-0.0001m) * 0.00001m', '-0.000000001'
    yield '0m * (-999.99m)', '0'
    yield 'decimal("9007199254740993") - 9007199254740992m', '1'
    yield '(-3m) + 2.005m', '-0.995'
    yield '(-3m) - (-3.0000000001m)', '0.0000000001'
    yield '(-1.005m) * 0.01m', '-0.01005'
    yield '999999999999999999m * 999999999999999999m', '999999999999999998000000000000000001'
    yield '(-0.125m) / (-0.0005m)', '250'
    yield '1m / 1099511627776m', '0.0000000000009094947017729282379150390625'
    yield '1m.divide(8m, 2147483647, RoundingMode.Up)', '0.125'
    yield '1m.divide(6m, 36, RoundingMode.HalfEven)', '0.1' + '6' * 34 + '7'
    yield '(-1m).divide(40m, 2, RoundingMode.HalfEven)', '-0.02'
    yield '0m.divide(-3m, 5, RoundingMode.Floor)', '0'
    yield '(-0.004m).round(2, RoundingMode.HalfUp)', '0'
    yield '9.995m.round(2, RoundingMode.HalfUp)', '10'
    yield '1.235m.round(2, RoundingMode.HalfEven)', '1.24'
    yield '0.05001m.round(1, RoundingMode.HalfDown)', '0.1'
    yield '(-0.0001m).round(2, RoundingMode.Floor)', '-0.01'
    yield '0.005m.round(2, RoundingMode.HalfEven)', '0'
    yield '(-0.0005m).round(3, RoundingMode.HalfDown)', '0'
    yield '(-0.00999m).round(3, RoundingMode.Ceiling)', '-0.009'
    yield '0.01m / 1m', '0.01'
    yield '0.01m.divide(1m, 2147483647, RoundingMode.HalfUp)', '0.01'
    yield '(-1m).divide(7m, 12, RoundingMode.HalfEven)', '-0.142857142857'
    for mode, plus, minus in zip(MODES, '3223232', '3223322'):
        yield f'2.5m.round(0, RoundingMode.{mode})', plus
        yield f'(-5m).divide(2m, 0, RoundingMode.{mode})', '-' + minus
    for digits in (9, 64, 513):
        nines, zeros = '9' * digits, '0' * digits
        yield f'decimal("{nines}.9") + 0.1m', '1' + zeros
        yield f'1m - decimal("0.{zeros}1")', '0.' + nines + '9'
        yield f'decimal("{nines}.995").round(2, RoundingMode.HalfUp)', '1' + zeros
        yield f'decimal("{nines}") * 9m', '8' + nines[1:] + '1'
        yield f'decimal("{nines}") / 9m', '1' * digits


def program(body):
    return 'class App { run() {\n' + body + '\nreturn 0.0; } }'


def cases():
    yield (EXAMPLE / 'main.nx').read_text(), '0.3\n65.84\n0.125\n0.33\n-1.01\n', 0
    expected, lines = [], []
    for expr, text in vectors():
        lines.append(f'console.log({expr});')
        expected.append(text)
    for expr in ('1.00m == decimal("1")', '-2m < -1.99m', '0.001m > 0m',
                 '9007199254740992m != 9007199254740993m',
                 'decimal("-3") <= -3m', '10m >= 9.999999999999999999999m'):
        lines.append(f'if ({expr}) {{ console.log("yes"); }}')
        expected.append('yes')
    yield program('\n'.join(lines)), '\n'.join(expected) + '\n', 0
    for expr, error in [('subtotal / 0m', 1), ('subtotal.divide(0m, p, RoundingMode.Up)', 1),
                        ('subtotal / 3m', 2), ('decimal("1.2.3")', 3),
                        ('subtotal.round(p, RoundingMode.HalfUp)', 4),
                        ('decimal("")', 3), ('decimal("+")', 3),
                        ('decimal(".1")', 3), ('decimal("1.")', 3),
                        ('decimal("1e2")', 3), ('decimal("２０")', 3),
                        ('decimal(" 1")', 3)]:
        yield '''import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Errors } from './errors.nx';
class App {
  constructor(private errors: Errors) {}
  amount(p: int): decimal {
    let subtotal = decimal("9999.99") + 0.01m;
    return (subtotal * 9m) + (EXPR);
  }
  @UseInterceptor(Errors)
  run() { console.log(this.amount(-1)); return 0.0; }
}'''.replace('EXPR', expr), str(error) + '\n', 1


def failure_cases():
    # Success and unwinding in nested calculations must leave no live
    # slots, including a former quotient overwritten inside a loop.
    yield program('''let value = decimal("2.5");
let amount = value * 123m + 0.1m;
if (amount > value) { console.log(amount.divide(7m, 10, RoundingMode.Up)); }'''), '43.9428571429\n', 0
    yield program('''let current = 0m;
for (let i = 0; i < 40; i = i + 1) {
  current = (current + 0.5m).divide(1m, 1, RoundingMode.HalfEven);
}
console.log(current);'''), '20\n', 0
    yield program('''let t = decimal(i64(-9223372036854775808));
let r = (t + 0.005m).round(2, RoundingMode.HalfEven);
console.log(r);'''), '-9223372036854775808\n', 0
    yield from cases()


def examples(sdk, target, work):
    cli = sdk / 'bin/naxus'
    (work / 'naxus.toml').write_text(f'name="money"\nversion="1"\ntarget="{target}"\nentry="main.nx"\n')
    shutil.copyfile(EXAMPLE / 'errors.nx', work / 'errors.nx')
    for index, (source, expected, status) in enumerate(cases()):
        (work / 'main.nx').write_text(source)
        for profile in ('debug', 'release'):
            out = work / 'out' / profile
            command = [cli, 'build'] + (['--release'] if profile == 'release' else [])
            build = subprocess.run(command, cwd=work, text=True, capture_output=True, timeout=60)
            assert not build.returncode, (index, target, profile, build.stdout, build.stderr)
            exe = [out / 'money'] if target == 'native' else [
                'node', '--input-type=module', '-e',
                'const m=await import(process.argv[1]);process.exitCode=(m.status ?? 0)|0;',
                (out / 'main.mjs').as_uri()]
            run = subprocess.run(exe, cwd=work, text=True, capture_output=True, timeout=20)
            assert (run.returncode, run.stdout) == (status, expected), (
                index, target, profile, run.returncode, run.stdout, run.stderr, expected)
        print(target, index, 'Debug/Release OK', flush=True)


def check(sdk, target, work):
    cli = sdk / 'bin/naxus'
    examples(sdk, target, work)
    # A program that only prints text must not pull the decimal archive
    # member or generated helpers into either profile.
    unused = '''class App {
  text(value: string): string { return value.substring(0, 2); }
  run() { console.log(this.text("okay")); return 0.0; }
}'''
    for variant in ('plain', 'file', 'import', 'dead'):
        source = unused
        if variant == 'file':
            (work / 'amount.nx').write_text(
                'class Amount { read(s: string): decimal { return decimal(s) / 8m; } }')
        if variant == 'import':
            source = "import { Amount } from './amount.nx';\n" + source
        if variant == 'dead':
            source = source.replace('  run()', '  dead(s: string): decimal { return decimal(s) / 8m; }\n  run()')
        (work / 'main.nx').write_text(source)
        for profile in ('debug', 'release'):
            out = work / 'out' / profile
            command = [cli, 'build'] + (['--release'] if profile == 'release' else [])
            subprocess.run(command, cwd=work, check=True, timeout=30, stdout=subprocess.PIPE)
            if target == 'native':
                symbols = subprocess.check_output(['nm', '-gUj', out / 'money'], text=True)
                assert '_naxus_decimal_' not in symbols, (variant, symbols)
            else:
                js = (out / 'main.mjs').read_text()
                assert 'NxDecimalError' not in js and '1000000000n' not in js, variant
        print(target, variant, 'no live decimal code', flush=True)

    if target == 'native':
        # Observe the compiler's own constant path independently of the
        # SDK arithmetic, including the integer and HalfUp specializations.
        driver = sdk / 'bin/naxus-compiler'
        main, ir = work / 'main.nx', work / 'literal.ll'
        main.write_text(program('console.log(00012.3400m);'))
        subprocess.run([driver, 'compile', main, sdk / 'packages', ir], check=True, cwd=work)
        code = ir.read_text()
        assert '12.34' in code and '00012.3400' not in code
        assert 'call ptr @naxus_decimal_read' not in code and 'call ptr @naxus_decimal_parse' not in code
        main.write_text(program('console.log(decimal(5)); console.log(1.235m.round(2, RoundingMode.HalfUp));'))
        subprocess.run([driver, 'compile', main, sdk / 'packages', ir], check=True, cwd=work)
        code = ir.read_text()
        assert 'call ptr @nx.decimal.halfup' in code and 'call ptr @nx.decimal.integer' in code

        (work / 'item.nx').write_text('struct Item { name: string; n: i64; }')
        (work / 'main.nx').write_text("""import { Process } from '@naxus/process/process';
import { Item } from './item.nx';
class App {
  constructor(private process: Process) {}
  run() {
    let args = this.process.args();
    let rows = Json.decode<List<Item>>(args[0]);
    if (Json.peekDecodeOk()) { console.log(rows[0].n); }
    return 0.0;
  }
}""")
        for profile in ('debug', 'release'):
            command = [cli, 'build'] + (['--release'] if profile == 'release' else [])
            subprocess.run(command, cwd=work, check=True, timeout=30)
            binary = work / 'out' / profile / 'money'
            raw = '[{"name":"x","n":9007199254740993}]'
            assert subprocess.check_output([binary, raw]) == b'9007199254740993\n'
            symbols = subprocess.check_output(['nm', '-gUj', binary], text=True)
            assert '_naxus_decimal_' not in symbols, symbols

    for invalid in ('1m.round(-1, RoundingMode.Up)', '1m.divide(2m, -1, RoundingMode.Down)',
                    'decimal(1.0)', '1m + 1.0', '1m.round(2, RoundingMode.Other)'):
        (work / 'main.nx').write_text(program('console.log(' + invalid + ');'))
        result = subprocess.run([cli, 'check'], cwd=work, text=True, capture_output=True, timeout=15)
        assert result.returncode == 1, (invalid, result)
        if '-1,' in invalid:
            assert 'negative decimal scale' in result.stdout, result


def verify(sdk, targets, tracked):
    for target in targets:
        with TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            check(sdk, target, work)
            if tracked and target == 'native':
                from decimal_member import archive, track
                archive(sdk, work)
                track(sdk, work, failure_cases())


def from_package(sdk, targets, tracked):
    # The release candidate still uses the standalone runtime. First
    # execute every arithmetic and error case against the exact package.
    for target in targets:
        with TemporaryDirectory() as tmp:
            examples(sdk, target, Path(tmp).resolve())
    # Only the isolated development copy may contain the checked member.
    tools = runpy.run_path(str(Path(__file__).with_name('test-sdk.py')))
    with TemporaryDirectory() as tmp:
        copy = shutil.copytree(sdk, Path(tmp).resolve() / 'sdk')
        tools['build_archives'](copy, copy / 'bin/naxus-compiler')
        tools['checksums'](copy)
        verify(copy, targets, tracked)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Enable assertions')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    parser.add_argument('--target', choices=('js', 'native'))
    parser.add_argument('--track', action='store_true', help='Compare native members with allocation tracking')
    parser.add_argument('--from-package', action='store_true',
                        help='Test the packaged SDK, then build the development members in a copy')
    args = parser.parse_args()
    run = from_package if args.from_package else verify
    run(args.sdk.resolve(), [args.target] if args.target else ['native', 'js'], args.track)
