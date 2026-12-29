"""Exercise M26.1.1–4 through the public self-hosted SDK, including workspace dispatch."""
from pathlib import Path
import argparse
import shutil
import subprocess
from tempfile import TemporaryDirectory
from js_modules import verify_modules
from js_reachability import verify_reachability
from js_browser import verify_browser_bindings
from sdk_baseline import preflight


def verify(sdk, folder):
    cli = sdk / 'bin/naxus'
    packages = Path(__file__).resolve().parents[2] / 'packages/@naxus'
    for package in packages.iterdir():
        if package.is_dir():
            manifest = package / 'naxus.toml'
            assert 'type = "module"' in manifest.read_text()
            assert (sdk / 'packages/@naxus' / package.name / manifest.name).read_bytes() == manifest.read_bytes()

    def call(*args, error=None, cwd=folder):
        result = subprocess.run([cli, *args], cwd=cwd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=30, text=True)
        assert (result.returncode == 0 if error is None else result.returncode > 0 and error in result.stdout), (
            args, error, result.returncode, result.stdout)
        return result.stdout

    app = folder / 'demo'
    module = folder / 'display'
    app.mkdir()
    module.mkdir()
    (folder / 'naxus.workspace.toml').write_text('[members]\ndemo="demo"\ndisplay="display"\n')
    config = app / 'naxus.toml'
    entry = app / 'main.nx'
    out = folder / '.naxus/out/demo'
    native = out / 'debug/demo'
    js = out / 'debug/main.mjs'
    package = ('--package', 'demo')
    header = 'name="display"\nversion="1"\ntype="module"\n'
    table = '[target.native]\nsrc="src/native"\n[target.js]\nsrc="src/js"\n'
    dependency = module / 'naxus.toml'
    dependency.write_text(header + table)
    (module / 'main.nx').write_text('not an application')
    for target in ('js', 'native'):
        src = module / 'src' / target
        src.mkdir(parents=True)
        (src / 'title.nx').write_text(f'class Title {{ text(): string {{ return "{target}"; }} }}')

    def select(target, deps=''):
        config.write_text('name="demo"\nversion="1"\ntype="application"\n'
                          f'target="{target}"\nentry="main.nx"\n' + deps)

    def execute(target):
        command = [native] if target == 'native' else ['node', js]
        return subprocess.run(command, check=True, capture_output=True, timeout=10).stdout

    select('native')
    assert call('--dry', 'build').strip() == 'demo#build'
    for source, expected in [
        ('return "Hello";', 'Hello\n'),
        ('return "Hello, " + "世界";', 'Hello, 世界\n'),
        ('let s="一"; let old=s; s=s+"二"; console.log(old); console.log(s); return 0.0;', '一\n一二\n'),
        ('let x="a"; let y=x+"b"; return y+x;', 'aba\n'),
        (r'''console.log('日本語 " \\'); console.log(""); console.log("end"); return 0.0;''',
         '日本語 " \\\\\n\nend\n'),
    ]:
        entry.write_text('class App { run() { ' + source + ' } }')
        for target in ('native', 'js', 'native', 'js', 'js'):
            select(target)
            other = native if target == 'js' else js
            prior = other.read_bytes() if other.exists() else None
            call(*package, 'check')
            call(*package, 'build')
            assert execute(target) == expected.encode()
            if prior is not None:
                assert other.read_bytes() == prior
    for body, expected in [
        ('run(){let x=9007199254740993; console.log(x+2); '
         'console.log(9223372036854775807+1);console.log(9/2); console.log(5%3);return 0.0;}',
         '9007199254740995\n-9223372036854775808\n4\n2\n'),
        ('run(){let x=1.5; console.log(x/3.0);console.log(1.0/3.0);'
         'console.log(1000000.0);console.log(123456.5);return 0.0;}',
         '0.5\n0.333333\n1e+06\n123456\n'),
        ('scale(a:int,b:int):int{return a*10+b;} '
         'run(){let n=0;for(let i=0;i<5;i=i+1){if(i<3){n=n+i;}else{n=n+10;}}'
         'console.log(this.scale(n,4));return 0.0;}', '234\n'),
        ('label(n:int):string{if(n<3){return "yes";}return "no";} '
         'say(x:string):void{console.log(x);} run(){this.say(this.label(2));return this.label(3);}',
         'yes\nno\n'),
    ]:
        entry.write_text('class App {' + body + '}')
        for target in ('native', 'js'):
            select(target)
            call(*package, 'check')
            call(*package, 'build')
            assert execute(target) == expected.encode(), (target, body, execute(target))
    assert 'function divide(' not in js.read_text() and 'function formatDouble(' not in js.read_text()
    call(*package, 'build', '--release')
    assert (out / 'release/main.mjs').read_bytes() == js.read_bytes()
    for expr in ('1/0', '(0-9223372036854775807-1)/(0-1)', '(0-9223372036854775807-1)%(0-1)'):
        entry.write_text('class App {run(){console.log(' + expr + ');return 0.0;}}')
        call(*package, 'build')
        trap = subprocess.run(['node', js], capture_output=True, timeout=10)
        assert trap.returncode and b'RangeError' in trap.stderr, (expr, trap.stderr)
    # Only the harness adapts the module's numerical result to a process exit.
    def parity(body, stdout, status=0):
        entry.write_text('class App {\n' + body + '\n}')
        for target in ('native', 'js'):
            select(target)
            call(*package, 'check')
            call(*package, 'build')
            command = [native] if target == 'native' else [
                'node', '--input-type=module', '-e',
                'const m=await import(process.argv[1]);process.exitCode=(m.status ?? 0)|0;', js.as_uri()]
            result = subprocess.run(command, capture_output=True, timeout=10)
            assert (result.stdout, result.returncode, result.stderr) == (stdout.encode(), status, b''), (
                target, body, result)

    parity('run(){let n=9223372036854775807; let low=n+1; console.log(low);'
           'console.log(low-1);console.log(n*2);console.log(low/(0-2));'
           'console.log((0-7)/3);console.log((0-7)%3);console.log(7%(0-3));'
           'console.log(9007199254740993-9007199254740992);return 0.0;}',
           '-9223372036854775808\n9223372036854775807\n-2\n4611686018427387904\n-2\n-1\n1\n1\n')
    parity('run(){let n=1;console.log(n<<63);console.log((0-5)>>1);'
           'console.log(5&3);console.log(5|3);console.log(5^3);return 0.0;}',
           '-9223372036854775808\n-3\n1\n7\n6\n')
    assert 'function shift(' in js.read_text() and 'function divide(' not in js.read_text()
    parity('run(){let s="";console.log(s.length());console.log(s.indexOf(""));'
           'console.log(s.codePointAt(0));console.log(s.byteOffset(0));console.log(s.scalarIndex(0));'
           'console.log(s.substring(0,0));return 0.0;}', '0\n0\n-1\n0\n0\n\n')
    parity('run(){let s="A𠮷界é";console.log(s.length());console.log(s.substring(1,3));'
           'console.log(s.codePointAt(1));console.log(s.codePointAt(5));'
           'console.log(s.byteOffset(2));console.log(s.scalarIndex(3));console.log(s.scalarIndex(5));'
           'console.log(s.byteOffset(5));console.log(s.scalarIndex(11));'
           'console.log(s.indexOf("界"));console.log(s.indexOf("x"));'
           'console.log(s.substring(5,5));console.log(s.byteOffset(0-1));'
           'console.log(s.scalarIndex(9223372036854775807));return 0.0;}',
           '5\n𠮷界\n134071\n-1\n5\n-1\n2\n11\n5\n2\n-1\n\n-1\n-1\n')
    call(*package, 'build', '--release')
    assert (out / 'release/main.mjs').read_bytes() == js.read_bytes()
    parity('run(){let s="𠮷";if(s.startsWith("𠮷")){if(s.endsWith("")){'
           'if(s.contains("𠮷")){if(s+"é"=="𠮷é"){console.log(s);}}}}return 0.0;}', '𠮷\n')
    assert 'function ' not in js.read_text().split('function main')[0]
    parity('mark(n:int):int{console.log(n);return n;} pair(a:int,b:int):int{return a*10+b;}'
           'run(){let x=1;let old=x;x=this.pair(this.mark(x),this.mark(2));'
           'console.log(old);console.log(x);console.log(this.mark(3)-this.mark(4));'
           'for(let i=0;i<2;i=i+1){if(i==1){console.log(this.mark(5));}}return 0.0;}',
           '1\n2\n1\n12\n3\n4\n-1\n5\n5\n')
    parity('run(){return 1.0;}', '', 1)
    parity('run(){if(true){return 7.0;}return 0.0;}', '', 7)
    parity('value():double{return 3.5;} run(){return this.value();}', '', 3)
    assert 'process.' not in js.read_text()
    for body in ('let s="𠮷";console.log(s.substring(0,2));',
                 'let n=64;console.log(1<<n);', 'let n=0-1;console.log(1>>n);',
                 'let n=0;console.log(1/n);', 'let n=0;console.log(1%n);',
                 'let n=0-9223372036854775807-1;console.log(n/(0-1));',
                 'let n=0-9223372036854775807-1;console.log(n%(0-1));'):
        entry.write_text('class App {run(){' + body + 'return 0.0;}}')
        for target in ('native', 'js'):
            select(target)
            call(*package, 'build')
            result = subprocess.run([native] if target == 'native' else ['node', js],
                                    capture_output=True, timeout=10)
            assert result.returncode != 0 and not result.stdout, (target, body, result)
            if target == 'js':
                assert b'RangeError' in result.stderr, result.stderr
    entry.write_text('class App {run(){return "ok";}}')
    call(*package, 'build')
    # compile retains its standalone LLVM contract even in a JS application.
    call('compile', 'main.nx', '-o', 'probe.ll', cwd=app)
    assert 'define' in (app / 'probe.ll').read_text()
    prior = js.read_bytes()
    for code, reason in [('let xs=new List<int> {};return 0.0;', 'NX2603'), ('return missing;', 'missing'),
                         ('return 0.0;', 'NX2620')]:
        prefix = '@Requires("os") ' if reason == 'NX2620' else ''
        entry.write_text(prefix + 'class App { run() { ' + code + ' } }')
        for task in ('check', 'build'):
            call(*package, task, error=reason)
        assert js.read_bytes() == prior
    entry.write_text('import { Process } from "@naxus/process/process"; class App { run(){return 0.0;} }')
    assert 'supported: native' in call(*package, 'check', error='NX2604')
    entry.write_text('import { Title } from "display/title"; class App { constructor(private title: Title) {} run(){return this.title.text();} }')
    call(*package, 'check', error='NX2612')
    deps = '[dependencies]\ndisplay="workspace:display"\n'
    # A root main.nx is the public entry, even with per-target source
    # directories. An invalid entry must not fall through to display/title.
    for target in ('native', 'js'):
        select(target, deps)
        call(*package, 'build', error='parse')
    # Keep the invalid source off the entry path to check that only the
    # selected implementation is loaded for a module without a public entry.
    (module / 'main.nx').rename(module / 'unused.nx')
    for target in ('native', 'js', 'native'):
        select(target, deps)
        call(*package, 'build')
        assert execute(target) == (target + '\n').encode()
    # Compare warm round trips with clean builds, including edits made
    # while the other target is selected.
    for first, other in [('js', 'native'), ('native', 'js')]:
        source = module / 'src' / first / 'title.nx'
        artifact = js if first == 'js' else native
        for edit in (False, True):
            select(first, deps)
            call(*package, 'build')
            select(other, deps)
            if edit:
                source.write_text(source.read_text().replace(f'"{first}"', f'"{first}-edited"'))
            call(*package, 'build')
            select(first, deps)
            call(*package, 'build')
            warm = artifact.read_bytes()
            assert execute(first) == (first + ('-edited' if edit else '') + '\n').encode()
            call('clean', cwd=app)
            assert not artifact.exists()
            call(*package, 'build')
            assert artifact.read_bytes() == warm, (first, edit)
    select('js', deps)
    dependency.write_text(header + table.split('[target.js]')[0])
    call(*package, 'build', error='NX2604')
    dependency.write_text(header + table.replace('src/js', 'src/missing'))
    call(*package, 'check', error='NX2606')
    dependency.write_text(header + table)
    entry.write_text(entry.read_text().replace("display/title", "display/missing"))
    call(*package, 'check', error='NX2613')
    select('wasm')
    call('build', error='NX2601', cwd=app)
    select('native')
    for code, reason in [
        ('@Requires() class App { run(){return 0.0;} }', None),
        ('class App { @Requires("heap","runtime") run(){let a=new List<int> {}; return 0.0;} }', None),
        ('@Requires() class App { run(){let a=new List<int> {}; return 0.0;} }', 'requires heap'),
        ('class App { @Requires() run(){return this.f();} f(): double {console.log("x"); return 0.0;} }', 'requires os'),
        ('@Requires("os","os") class App { run(){return 0.0;} }', 'NX2620'),
        ('@Requires("dom") class App { run(){return 0.0;} }', 'NX2620'),
    ]:
        entry.write_text(code)
        call(*package, 'check', error=reason)
    # Subscription callbacks execute later but remain subject to the caller's contract.
    for allowed, reason in [('', 'requires heap'), ('"heap","runtime"', 'requires os'),
                            ('"os","heap","runtime"', None)]:
        entry.write_text('class App { @Requires(' + allowed + ') run(){'
                         'let updates = new Subject<int>(); updates.subscribe(x => console.log(x));'
                         'updates.next(1); updates.complete(); return 0.0;} }')
        call(*package, 'check', error=reason)
    for allowed, reason in [('', 'requires os'), ('"os","heap","runtime"', None)]:
        entry.write_text('class App { async load(id: int): Future<int> { await Task.yield(); return id; } '
                         '@Requires(' + allowed + ') async run() { '
                         'let [a,b] = await Task.all([this.load(1),this.load(2)]); return 0.0; } }')
        call(*package, 'check', error=reason)
        entry.write_text('class App { @Requires(' + allowed + ') run(){ '
                         'Thread.scope(scope => { let job = scope.spawn(() => { return 1; }); '
                         'console.log(job.join()); }); return 0.0; } }')
        call(*package, 'check', error=reason)
    select('js')
    for allowed, reason in [('', 'requires heap'), ('"heap"', None)]:
        entry.write_text('class App { @Requires(' + allowed + ') run(){let s="a"; return s+"b";} }')
        call(*package, 'build', error=reason)
    assert execute('js') == b'ab\n'
    select('native')
    # A recovery edge can select a handler even if the normal body is pure.
    recovery = Path(__file__).resolve().parents[2] / 'examples/io/fallback'
    shutil.copyfile(recovery / 'file-fallback.nx', app / 'file-fallback.nx')
    (app / 'file-service.nx').write_text((recovery / 'file-service.nx').read_text().replace(
        'return this.files.readText(path);', 'return path;'))
    entry.write_text((recovery / 'main.nx').read_text().replace('run()', '@Requires() run()'))
    for cmd in ('check', 'build'):
        call(*package, cmd, error='App.run -> FileService.read -> FileFallback.error')
    # Force the checked call path even when an injected result could be folded.
    leaf = app / 'leaf.nx'
    worker = app / 'worker.nx'
    entry.write_text('import { Worker } from "./worker.nx"; class App { '
                     'constructor(private worker: Worker) {} @Requires() run(){return this.worker.work();} }')
    worker.write_text('import { Leaf } from "./leaf.nx"; class Worker { '
                      'constructor(private leaf: Leaf) {} work(): double {return this.leaf.work();} }')
    leaf.write_text('class Leaf { work(): double {let a="a";let b=a;let c=a+b;return 1.0;} }')
    for cmd in ('check', 'build'):
        call(*package, cmd, error='App.run -> Worker.work -> Leaf.work requires heap')
    leaf.write_text('class Leaf { work(): double {let a=1.0;let b=a;return b+a;} }')
    call(*package, 'build')
    worker.write_text('class Worker { @Requires("os") work(): double {return 1.0;} }')
    call(*package, 'build', error='Worker.work requires os')
    worker.write_text('class Worker { @Requires() work(): double {return 1.0;} }')
    call(*package, 'build')
    for target in ('js', 'native'):
        select(target)
        worker.write_text('import { Leaf } from "./leaf.nx"; class Worker { '
                          'constructor(private leaf: Leaf) {} work(): double {return this.leaf.work();} }')
        leaf.write_text('class Leaf { work(): double {let a="a";let b=a;let c=a+b;return 1.0;} }')
        for cmd in ('check', 'build'):
            call(*package, cmd, error='App.run -> Worker.work -> Leaf.work requires heap')
        leaf.write_text('class Leaf {work(): double {return 0.0;}}')
        call(*package, 'check')
        call(*package, 'build')
        assert execute(target) == b''
    select('js')
    entry.write_text('import { Worker } from "./worker.nx"; class App { '
                     'constructor(private worker: Worker) {} run(){console.log(this.worker.work());return 0.0;} }')
    leaf.write_text('class Leaf {work(): double {return 9.0;}}')
    call(*package, 'build')
    assert execute('js') == b'9\n'
    saved = js.read_bytes()
    for file, source, line, col, op in [
        (leaf, 'class Leaf {\n  work(): double {\n    let xs = new List<int> {};\n    return 0.0;}}', 3, 14, 'list'),
        (entry, 'class App {\n  run(){\n    let s="𠮷"; let a=new List<int> {};return 0.0;}}', 3, 22, 'list'),
        (entry, 'class App {\n  private count = new Subject<int>();\n  run(){return 0.0;}}', 2, 11, 'static:Object:App.count'),
        (entry, 'class App {\n  worker(n:int,a:List<int>):int{return a.length();}\n  run(){return 0.0;}}', 2, 16, 'parameter'),
        (entry, 'class App {\n  run(){\n    let a=[1,2];return 0.0;}}', 3, 11, 'array'),
    ]:
        file.write_text(source)
        for cmd in ('check', 'build'):
            call(*package, cmd, error=f'{file}\n{line}\n{col}\nNX2603 unsupported JS operation: {op}')
        assert js.read_bytes() == saved
    predicates = ('class App { @Requires() run(){if(this.matches("A𠮷")){console.log("ok");}return 0.0;} '
                  'matches(s:string):boolean{if(s.startsWith("A")){if(s.endsWith("𠮷")){'
                  'return s.contains("𠮷");}}return false;} }')
    entry.write_text(predicates)
    call(*package, 'build')
    assert execute('js') == b'ok\n'
    entry.write_text(predicates.replace('s.contains("𠮷")', 's.indexOf("𠮷")==1'))
    for cmd in ('check', 'build'):
        call(*package, cmd, error='App.run -> App.matches requires runtime (text:index_of)')
    select('native')
    entry.write_text('class App { @Requires("os","runtime") join(text: string): string {'
                     'let alias=text;return alias+alias;} run(){return 0.0;} }')
    call(*package, 'check', error='App.join requires heap')
    select('js')
    entry.write_text('import { DecimalError } from "@naxus/math/decimal-error"; class App { run(){return "ok";} }')
    call(*package, 'build')
    assert execute('js') == b'ok\n'
    call('clean', cwd=app)
    assert not native.exists() and not js.exists()
    select('js')
    entry.write_text('@Requires() class App { run(){console.log("ok");return 0.0;} }')
    js.parent.mkdir(parents=True, exist_ok=True)
    js.write_text('unmanaged')
    call(*package, 'build', error='unmanaged output')
    assert js.read_text() == 'unmanaged'
    print('ES modules, manifest selection, native parity, constraints, diagnostics and publication passed')


def sdk_inputs(installed, w):
    # Mutate a copy only. A direct IR hit must still validate the SDK manifests.
    sdk = w / 'sdk'
    shutil.copytree(installed, sdk)
    nx = sdk / 'bin/naxus'
    config = w / 'naxus.toml'
    source = w / 'main.nx'

    def cmd(*args, status=0, match=''):
        r = subprocess.run([nx, *args], cwd=w, capture_output=True, text=True, timeout=30)
        assert r.returncode == status and match in r.stdout, (args, r.returncode, r.stdout, r.stderr)

    config.write_text('name="js"\nversion="1"\ntype="application"\ntarget="native"')
    source.write_text('import { DecimalError } from "@naxus/math/decimal-error"; class App { run(){return "ok";} }')
    cmd('build')
    compile_args = ('compile', 'main.nx', '--incremental', '--explain-cache', '-o', 'proof.ll')
    cmd(*compile_args, match='IR cache hit')
    cmd(*compile_args, match='IR cache hit')
    manifest = sdk / 'packages/@naxus/math/naxus.toml'
    manifest.write_text(manifest.read_text() + '[target.js]\nsrc="."\n')
    cmd(*compile_args, status=1, match='NX2604')
    config.write_text(config.read_text().replace('native', 'js'))
    cmd('build')
    cmd('check', 'main.nx', '--workers', '2')
    assert (w / 'out/debug/js').exists() and (w / 'out/debug/main.mjs').exists()
    manifest.unlink()
    cmd('check', status=1, match='NX2608')
    manifest.write_text('invalid')
    cmd('check', status=1, match='NX2609')
    source.write_text('import { Missing } from "@naxus/missing/missing"; class App { run(){return "ok";} }')
    cmd('check', status=1, match='NX2607')
    source.write_text('import { read } from "./read.nx"; class App { run(){return "ok";} }')
    (w / 'read.nx').write_text('extern function read(): int;')
    cmd('check', status=1, match='NX2602')
    print('SDK cache invalidation, name js, missing and invalid manifests, FFI passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk', type=Path)
    parser.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    sdk = args.sdk.resolve()
    preflight(sdk, run_js=True)
    if args.preflight:
        raise SystemExit(0)
    verify_reachability(sdk)
    verify_modules(sdk)
    verify_browser_bindings(sdk)
    with TemporaryDirectory(prefix='naxus-js-') as tmp:
        verify(sdk, Path(tmp).resolve())
    with TemporaryDirectory(prefix='naxus-js-inputs-') as tmp:
        sdk_inputs(sdk, Path(tmp).resolve())
