"""Install the built archive with a real, isolated mise, then exercise the SDK."""
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import xml.etree.ElementTree as ET
import os
import shutil
import socket
import subprocess
import sys

root = Path(__file__).resolve().parents[3] / 'compiler'
version = subprocess.check_output([root/'out/sdk-target/release/naxus', '--version'], text=True).split()[1]
local = sys.argv[1:] == ['--local']
published = local or sys.argv[1:] == ['--self-hosted']
directory = 'local-dist' if local else 'dist' if published else 'seed-dist'
archive = root/'out'/directory/f'naxus-{version}-macos-arm64.tar.gz'
digest = archive.with_suffix('.gz.sha256').read_text().split()[0]
assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
mise = shutil.which('mise')
with TemporaryDirectory() as temp:
    base = Path(temp).resolve()
    env = dict(HOME=str(base), TMPDIR=str(base), PATH='/usr/bin:/bin:/usr/sbin:/sbin',
               MISE_DATA_DIR=str(base/'data'), MISE_CACHE_DIR=str(base/'cache'),
               MISE_CONFIG_DIR=str(base/'config'), MISE_STATE_DIR=str(base/'state'),
               MISE_OFFLINE='1', MISE_NOT_FOUND_AUTO_INSTALL='0')
    workspace = base/'external work'
    workspace.mkdir()
    (workspace/'mise.toml').write_text(
        f'[tools."http:naxus"]\nversion = "{version}"\nurl = "{archive.as_uri()}"\n'
        f'checksum = "sha256:{digest}"\nbin_path = "bin"\n')
    def run(*args, cwd=workspace, code=0, **kw):
        p = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, **kw)
        assert p.returncode == code, (args, p.returncode, p.stdout, p.stderr)
        return p.stdout.strip()

    def private_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return str(sock.getsockname()[1])

    def template_port(folder):
        port = private_port()
        for file in (folder/'src/main.nx', folder/'spec/health.spec.nx'):
            text = file.read_text()
            assert '8080' in text, file
            file.write_text(text.replace('8080', port))
        return port

    config = workspace/'mise.toml'
    correct = config.read_text()
    config.write_text(correct.replace(digest, '0'*64))
    run(mise,'trust')
    failed = subprocess.run([mise,'install'],cwd=workspace,env=env,capture_output=True,text=True)
    assert failed.returncode and 'checksum' in failed.stderr.lower(),failed.stderr
    config.write_text(correct)
    run(mise,'trust')
    run(mise,'install')
    nx = Path(run(mise,'which','naxus'))
    assert base in nx.resolve().parents, nx
    sdk = nx.resolve().parents[1]
    assert not (sdk/'stdlib').exists()
    assert {p.name for p in (sdk/'packages').iterdir()} == {'@naxus'}
    for module in (sdk/'packages/@naxus').iterdir():
        if module.is_dir():
            assert 'type = "module"' in (module/'naxus.toml').read_text(), module
    for name in ('http/controller.nx', 'http/http-options.nx', 'orm/async/pool.c'):
        assert (sdk/'packages/@naxus'/name).is_file(), name
    # The ORM moved one directory deeper in M25.3. Verify its relative
    # includes inside the installed SDK even when libpq is not available.
    pool = sdk/'packages/@naxus/orm/async/pool.c'
    for line in pool.read_text().splitlines():
        if line.startswith('#include "'):
            header = (pool.parent/line.split('"')[1]).resolve()
            assert header.is_file() and sdk in header.parents, header
    assert run(mise,'exec','--','naxus','--version') == f'naxus {version}' + (' (self-hosted)' if published else '')
    server = Path(run(mise,'which','naxus-lsp'))
    assert server.resolve() == sdk/'bin/naxus-lsp'
    assert run(server, '--version') == f'naxus-lsp {version}'
    assert (sdk/'licenses/naxus-lsp/LICENSE').is_file()
    scripts = root.parent/'tools/lsp/scripts'
    print(run(sys.executable, '-B', scripts/'check-analyzer.py', '--sdk' if published else '--seed', sdk))
    if published:
        for helper in ('divide.mjs', 'format-double.mjs'):
            assert (sdk/'runtime/js'/helper).is_file()
        assert 'doctor: OK' in run(nx, 'doctor')
        assert run(sdk/'bin/naxus-pm', '--version') == f'pm {version}'
        for mode in ('off', 'fresh', 'reuse'):
            env['NAXUS_DAEMON'] = mode
            print(run(sys.executable, '-B', scripts/'test-lsp.py', server, sdk))
            print(run(sys.executable, '-B', scripts/'test-analysis.py', sdk))
            print(run(sys.executable, '-B', scripts/'test-delivery.py', sdk))
            print(run(sys.executable, '-B', scripts/'test-language.py', sdk))
        del env['NAXUS_DAEMON']
        run(nx, 'new', 'hello')
        run(nx, 'check', cwd=workspace/'hello')
        run(nx, 'test', '--all', cwd=workspace/'hello')
        assert run(nx, 'run', cwd=workspace/'hello') == 'Hello, Naxus!'
        # HTTP templates and web require the same self-hosted compiler
        # and packages as the language server. The Rust seed cannot check them.
        run(nx, 'new', 'my-api', '--template', 'http')
        api = workspace/'my-api'
        port = template_port(api)
        run(nx, 'check', cwd=api)
        run(nx, 'build', '--release', cwd=api)
        assert '2 passed' in run(nx, 'test', '--all', cwd=api)
        run(sys.executable, '-B', root/'scripts/preview-health.py', api/'out/release/my-api', port, cwd=api)
        print('HTTP template and /api/health on loopback OK', flush=True)
        web = workspace/'server'
        shutil.copytree(root/'examples/web', web)
        (web/'naxus.toml').write_text('name = "server"\nversion = "0.1.0"\n')
        port = private_port()
        main = web/'main.nx'
        main.write_text(main.read_text().replace("listen(19084)", f"listen({port})"))
        config = web/'http-config.nx'
        config.write_text(config.read_text().replace("this.http.limits(", 'this.http.bind("127.0.0.1"); this.http.limits('))
        run(nx, 'build', '--release', cwd=web)
        run(sys.executable, '-B', root/'scripts/preview-health.py', web/'out/release/server', port, cwd=web)
        (web/'spec').mkdir()
        (web/'spec/health.spec.nx').write_text("""import { Spec, Expect, TestApp, Server } from '@naxus/test';
@Server(19084)
class HealthSpec {
  @Spec() listens() {
    Expect.equal(TestApp.port(), 19084);
    Expect.equal(TestApp.get("/api/health"), "ok");
    Expect.equal(TestApp.status(), 200);
  }
}""".replace("19084", port))
        assert '1 passed' in run(nx, 'spec', cwd=web)
        print('installed web SDK and HTTP 200 ok',flush=True)
        for test in ('test-workspace.py', 'test-driver.py', 'test-pg-sdk.py'):
            subprocess.run([sys.executable, '-B', root/'scripts/bootstrap'/test, sdk], check=True)
        print('Self-hosted SDK installation, LSP, projects and workspace OK')
        sys.exit(0)
    print('mise install OK',version, flush=True)
    llvm = (root/'backend/llvm/VERSION').read_text().strip()
    doctor = run(nx, 'doctor')
    assert 'doctor: OK' in doctor and f'LLVM {llvm} (Naxus SDK' in doctor, doctor
    backend = sdk/'lib/libnaxus_llvm.dylib'
    for binary in (nx, server, backend):
        run('codesign', '--verify', '--strict', binary)
        details = subprocess.check_output(['codesign', '-dv', binary], env=env,
                                          text=True, stderr=subprocess.STDOUT)
        assert 'Signature=adhoc' in details and 'Authority=' not in details, binary.name
    for notice in ('LICENSE-LLVM.txt', 'LICENSE-zstd.txt'):
        assert (sdk/'licenses'/notice).is_file()
    # The CC override must only receive native objects and C/assembly inputs.
    cc = base/'verify-cc'
    cc.write_text("""#!/bin/sh
found=no
for arg in "$@"; do
  case "$arg" in
    *.ll|*.bc) exit 90 ;;
    */main.o) test -s "$arg" || exit 91; found=yes ;;
  esac
done
test "$found" = yes || exit 92
exec /usr/bin/xcrun --sdk macosx clang "$@"
""")
    cc.chmod(0o755)
    env['CC'] = str(cc)
    run(nx,'new','hello')
    run(nx,'new','hello',code=1)
    run(nx,'new','../escape',code=1)
    project = workspace/'hello'
    sub = project/'src'
    assert sub.is_dir()
    def cli(*args,code=0):
        return run(nx,*args,cwd=sub,code=code)
    cli('check')
    assert not (project/'out').exists()
    saved = base/'real.dylib'
    backend.rename(saved)
    try:
        cli('build', code=1)
        mock = base/'mismatch.c'
        mock.write_text('const char *nx_llvm_version_v1(void){return "0.0.0";} int nx_llvm_emit_v2(void){return 0;}')
        run('/usr/bin/xcrun', 'clang', '-dynamiclib', mock, '-o', backend)
        rejected = subprocess.run([nx, 'build'], cwd=sub, env=env, capture_output=True, text=True)
        assert rejected.returncode == 1 and f'expected {llvm}, found 0.0.0' in rejected.stderr, rejected
    finally:
        saved.replace(backend)
    print('LLVM backend version and missing library checks OK', flush=True)
    assert (sdk/'runtime/naxus_test.c').is_file()
    assert (sdk/'packages/@naxus/test/test-ffi.nx').is_file()
    assert '2 passed' in cli('test','--all')
    assert '1 passed' in cli('spec','--release')
    fixtures = root / 'scripts/compatibility/suites'
    for name in ('store.nx', 'service.nx'):
        shutil.copyfile(fixtures / name, sub / name)
    suite = sub / 'service.test.nx'
    source = (fixtures / suite.name).read_text()
    suite.write_text(source)
    cov = subprocess.run([nx,'test','--coverage','--all','--jobs','2','--json'],
                         cwd=sub,env=env,text=True,capture_output=True,check=True)
    assert [test['status'] for test in json.loads(cov.stdout)] == ['passed']*3+['skipped','passed']
    def coverage_rows(result):
        assert '\x1b' not in result.stderr and '.spec.nx' not in result.stderr
        return {label: cells for label,*cells in (
            [cell.strip() for cell in line.split('│')] for line in result.stderr.splitlines() if '│' in line)}
    rows = coverage_rows(cov)
    assert rows['File'] == ['Lines','Funcs','Stmts','Branches','Uncovered Lines'], rows
    assert rows['src/main.nx'][0] == rows['src/store.nx'][0] == '0%', rows
    assert rows['src/service.nx'] == ['50%','100%','66.7%','50%','6'], rows
    assert rows['Covered'] == ['2/5','2/4','3/6','1/2',''], rows
    # With id=0 we reach every line, but skip the return on the if line.
    suite.write_text(source.replace('this.service.find(1), 12','this.service.find(0), 0')
                     .replace('times(1)', 'times(0)'))
    single = subprocess.run([nx,'test','--coverage','--junit','one'],cwd=sub,env=env,
                            text=True,capture_output=True,check=True)
    assert ET.fromstring(single.stdout).get('tests') == '1'
    assert coverage_rows(single)['src/service.nx'] == ['100%','100%','66.7%','50%',''],single.stderr
    suite.write_text(source.replace('times(1)', 'times(2)'))
    failure = ET.fromstring(cli('test','one','--junit',code=1))
    assert failure.get('failures') == '1' and 'Mock.verify' in failure.find('testcase/failure').text
    suite.write_text(source.replace('this.service.find(1)', 'this.service.find(2)'))
    failed = cli('test','one',code=1)
    assert 'Unexpected mock call' in failed and 'FAIL  src/service.test.nx' in failed, failed
    suite.write_text(source.replace('this.service.find(1)', 'this.service.store'))
    cli('test',code=1)
    suite.write_text('invalid test source')
    settings = project/'naxus.toml'
    initial = settings.read_text()
    settings.write_text(initial + "\n[build]\noutput='dist'\noptimization=1\n[build.release]\noutput='bin'\noptimization=3\n")
    assert cli('run') == 'Hello, Naxus!' and (project/'dist/debug/hello').is_file()
    assert cli('run','--release') == 'Hello, Naxus!' and (project/'bin/release/hello').is_file()
    cli('clean')
    assert not (project/'dist/debug/hello').exists() and not (project/'bin/release/hello').exists()
    settings.write_text(initial)
    print('native test, spec, async, mock, coverage, private access and CI reports OK', flush=True)
    assert cli('run') == 'Hello, Naxus!'
    assert cli('run','--release','--','--help') == 'Hello, Naxus!'
    for profile in ['debug','release']:
        assert run(project/'out'/profile/'hello') == 'Hello, Naxus!'
    (project/'src/greeting-service.nx').write_text('class GreetingService { text() { return "edited"; } }')
    assert cli('run') == 'edited'
    (project/'src/main.nx').write_text('class App { run() { return 7.0; } }')
    cli('run',code=7)
    marker = project/'out/debug/keep'
    marker.write_text('keep')
    cli('clean')
    assert marker.read_text() == 'keep'
    assert not list((project/'.naxus').rglob('module.ll'))
    assert not (project/'out/debug/hello').exists() and not (project/'out/release/hello').exists()
    (project/'out/debug/hello').write_text('mine')
    cli('clean',code=1)
    cli('build',code=1)
    assert (project/'out/debug/hello').read_text() == 'mine'
    print('project, incremental edit, exit status and clean OK', flush=True)
    ffi=workspace/'ffi'
    shutil.copytree(root/'examples/ffi',ffi)
    (ffi/'naxus.toml').write_text('name = "ffi"\nversion = "0.1.0"\n')
    run(nx,'build','--link','demo.c',cwd=ffi)
    print('native C link OK')
