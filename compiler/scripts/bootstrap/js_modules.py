"""Module selection, diagnostics, shared initialization and publication through the SDK."""
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


def verify_modules(sdk):
    with TemporaryDirectory(prefix="naxus-modules-") as temp:
        exercise(sdk, Path(temp).resolve())


def exercise(sdk, root):
    def put(path, text):
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        return file

    def deps(*names):
        return '[dependencies]\n' + ''.join(f'{name}="workspace:{name}"\n' for name in names)

    def app(target, *names):
        put('app/naxus.toml', 'name="app"\nversion="1"\ntype="application"\n'
            f'target="{target}"\nentry="main.nx"\n' + deps(*names))

    def module(name, extra=''):
        put(name + '/naxus.toml', f'name="{name}"\nversion="1"\ntype="module"\n' + extra)

    def cmd(*args, fail=False):
        r = subprocess.run([sdk / 'bin/naxus', '--package', 'app', *args], cwd=root,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
        assert r.returncode == int(fail), (args, r.returncode, r.stdout)
        return r.stdout

    def reject(*messages):
        error = cmd('check', fail=True)
        for message in messages:
            assert message in error, (message, error)
        for flags in ([], ['--release']):
            assert cmd('build', *flags, fail=True) == error, error

    def snapshot():
        return {p: p.read_bytes() for p in (root / '.naxus').rglob('*') if p.is_file()}

    def build(target, expected):
        cmd('check')
        for profile in ('debug', 'release'):
            cmd('build', *(['--release'] if profile == 'release' else []))
            folder = root / '.naxus/out/app' / profile
            js = folder / 'main.mjs'
            command = ['node', js] if target == 'js' else [folder / 'app']
            r = subprocess.run(command, check=True, capture_output=True, text=True, timeout=10)
            assert r.stdout == expected + '\n' and not r.stderr, r
            if target == 'js':
                assert list(folder.rglob('*.mjs')) == [js]
        return js.read_text() if target == 'js' else ''

    names = ['app', 'search', 'local-files', 'one', 'two', 'shared']
    put('naxus.workspace.toml', '[packages]\n' + ''.join(f'{n}="{n}"\n' for n in names))
    for name in names[1:]:
        module(name)
    app('js', 'search')
    main = put('app/main.nx', '''import { Search } from "search/search";
class App { constructor(private search: Search) {} run(){console.log(this.search.value());return 0.0;} }''')
    source = '''// feature
import { Local } from "local-files/local";
class Search { constructor(private local: Local) {} value(): int {return this.local.read(7);} }'''
    search = put('search/src/search.nx', source)
    module('search', deps('local-files'))
    native = '[target.native]\nsrc="src/native"\n'
    tables = native + '[target.js]\nsrc="src/js"\n'
    site = f'{search}\n2\n23\n'
    route = 'app -> search -> local-files'
    module('local-files', native)
    reject(site, route, 'NX2604', 'target js', 'supported: native')
    module('local-files', tables)
    reject(site, route, 'NX2606', '/local-files/src/js')
    put('local-files/src/js/other.nx', 'class Other {}')
    reject(site, route, 'NX2613', '/local-files/src/js/local.nx')
    module('search')
    reject(site, route, 'NX2612')
    module('search', '[dependencies]\nlocal-files="1.0.0"\n')
    reject(site, route, 'NX2611')
    lock = put('naxus.lock', 'naxus-lock-v1 .naxus/packages\nlocal-files 1.0.0 ' + 'a'*64 + '\n')
    reject(site, route, 'NX2610')
    search.write_text('class Search { value(): int { return 1; } }')
    reject('NX2610', route, 'search/naxus.toml')
    lock.unlink()
    search.write_text(source)
    module('search', deps('local-files'))
    good = 'class Local { read(n: int): int {return n+1;} }'
    put('.naxus/out/app/debug/keep.txt', 'keep')
    for target, other in [('js', 'native'), ('native', 'js')]:
        app(target, 'search')
        module('local-files', tables + f'[paths]\n@alt="src/{other}"\n')
        leaf = put(f'local-files/src/{target}/local.nx', good)
        put(f'local-files/src/{other}/local.nx', 'invalid syntax')
        build(target, '8')
        before = snapshot()
        for bad, reason in [(good.replace('n: int', 'n: string').replace('n+1', '1'), '引数'),
                            (good.replace('): int', '): string').replace('n+1', '"x"'), 'expected int result'),
                            (good.replace('n+1', '"x"'), 'expected int result')]:
            leaf.write_text(bad)
            reject(reason)
            assert snapshot() == before
        put(f'local-files/src/{other}/helper.nx', 'class Helper { value(): int {return 42;} }')
        link = leaf.parent / 'linked.nx'
        link.symlink_to(f'../{other}/helper.nx')
        for spec in (f'../{other}/helper.nx', '@alt/helper', './linked.nx'):
            leaf.write_text(f'import {{ Helper }} from "{spec}"; class Local {{ constructor(private helper: Helper) {{}} '
                            'read(n: int): int {return this.helper.value();} }')
            reject('NX2615', route, str(leaf))
        link.unlink()
        leaf.write_text(f'import * from "../{other}"; ' + good)
        reject('NX2615', str(leaf))
        assert snapshot() == before
        put('local-files/src/common/helper.nx', 'class Helper { value(): int {return 2;} }')
        leaf.write_text('import { Helper } from "../common/helper.nx"; class Local { constructor(private helper: Helper) {} '
                        'read(n: int): int {return n+this.helper.value();} }')
        build(target, '9')
        warm = {p: b for p, b in snapshot().items() if p.is_relative_to(root / '.naxus/out')}
        cmd('clean')
        assert (root / '.naxus/out/app/debug/keep.txt').read_text() == 'keep'
        build(target, '9')
        for p, data in snapshot().items():
            if p.is_relative_to(root / '.naxus/out'):
                assert warm[p] == data
    # Both targets can share a root. A more specific target can also
    # live inside a generic source directory.
    module('local-files', tables.replace('src/js', 'src/native'))
    app('js', 'search')
    build('js', '9')

    module('local-files', tables.replace('src/js', 'src'))
    put('local-files/src/local.nx', good)
    build('js', '8')
    app('native', 'search')
    reject('NX2615', '../common/helper.nx')
    put('local-files/src/native/local.nx', good)
    build('native', '8')

    put('shared/src/counter.nx', '''class Counter {
  private count: int;
  next(): int { this.count=this.count+1; return this.count; }
}''')
    for name in ('one', 'two'):
        module(name, deps('shared'))
        put(name + '/src/item.nx', '''import { Counter } from "shared/counter";
class Item {
  private count: double;
  constructor(private counter: Counter) {}
  value(): int { this.count=this.count+1.0; console.log(this.count); return this.counter.next(); }
}''')
        put(name + '/src/' + name + '.nx', 'import { Item } from "./item.nx"; class ' + name.title() +
            ' { constructor(private item: Item) {} value(): int {return this.item.value();} }')
    for order in [('one', 'two'), ('two', 'one')]:
        main.write_text(''.join(f'import {{ {n.title()} }} from "{n}/{n}";' for n in order) + '''
class App {
  constructor(private one: One, private two: Two) {}
  run(){console.log(this.one.value()*10+this.two.value());console.log(this.one.value());return 0.0;}
}''')
        for target in ('native', 'js'):
            app(target, 'one', 'two')
            code = build(target, '1\n1\n12\n2\n3')
            if target == 'js':
                # Both int and double start at Number zero. Identify the
                # shared counter and the two independent counters by their writes.
                fields = re.findall(r'^let (\w+) = 0;', code, re.M)
                assert len(fields) == len(set(fields)) == 3, code
                ints = re.findall(r'^const (\w+)=\(\(\w+ \+ 1\) \| 0\);\n(\w+)=\1;', code, re.M)
                floats = re.findall(r"^const (\w+)=Number\(\w+ \+ Number\('1\.0'\)\);\n(\w+)=\1;", code, re.M)
                assert len(ints) == 1 and len(floats) == 2, code
                assert {slot for _, slot in ints + floats} == set(fields), code
    # The first failing branch should reflect the actual import order.
    module('shared', native)
    reject('NX2604', 'app -> two -> shared', 'two/src/item.nx')
    module('shared')
    main.write_text('import { Item } from "one/item"; import { Item } from "two/item"; class App { run(){return 0.0;} }')
    reject('ambiguous import', 'Item')
    put('app/item.nx', 'class Item {}')
    put('app/other/item.nx', 'class Item {}')
    main.write_text('import { Item } from "./item.nx"; import { Item } from "./other/item.nx"; class App { run(){return 0.0;} }')
    reject('duplicate', 'Item')
    print('Target isolation, import paths, typed API, atomic publication and shared initialization passed')
