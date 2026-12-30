"""Check the standard file operations and the direction of SDK dependencies."""
from hashlib import sha256
import os
import re
import shutil
import subprocess

from tooling_boundaries import uses_host_type


def check_boundaries(sdk):
    forbidden = re.compile(r"""\bnx_bootstrap_|bootstrap-ffi|\bfrom\s*['"]tooling|naxus_(?:driver|bootstrap)\.[hc]""")
    policy = re.compile(r'MigrationProject|migrations/|history-checksum|history-missing')

    def uses_tooling(source):
        # Quoted import paths and FFI symbols must remain visible.
        return uses_host_type(source) or forbidden.search(source) is not None

    for root in (sdk / 'lib/migrate', sdk / 'packages/@naxus'):
        for file in root.rglob('*.nx'):
            source = file.read_text()
            assert not uses_tooling(source), file
            if file.parent.name in ('io', 'path'):
                assert not policy.search(source), file
    for name in ('file_kind', 'sha256', 'io', 'io_*', 'path'):
        for file in (sdk / 'runtime').glob('naxus_' + name + '.[ch]'):
            source = file.read_text()
            assert not re.search(r'\bHost\b', source), file
            assert not forbidden.search(source) and not policy.search(source), file
    assert not uses_tooling('let header = "Host: 127.0.0.1:" + port;')
    assert not uses_tooling("let header = 'Host: ' + authority; // Host header")
    for mutation in ("import { Host } from 'tooling';", "import { Files } from 'tooling';",
                     'let header = "Host: " + authority; let host: Host;',
                     'let url = "http://example"; let host: Host;',
                     "import { X } from './bootstrap-ffi';", "nx_bootstrap_fs(", '#include "naxus_driver.h"'):
        assert uses_tooling(mutation), mutation
    assert policy.search('return "history-checksum";')
    for suffix in ('', '_debug'):
        host = sdk / f'lib/libnaxus_host{suffix}.a'
        members = subprocess.check_output(['/usr/bin/ar', 't', host], text=True).splitlines()
        assert 'file_kind.o' in members and 'bootstrap.o' not in members, members
    print('Standard modules and Migration SDK inputs are independent of tooling')


def check_cache(sdk, work, mode, flags):
    # Operate only on a copy. A seed may still bundle the legacy member.
    copy = work / 'sdk'
    shutil.copytree(sdk, copy)
    suffix = '_debug' if mode == 'debug' else ''
    assert not (copy / f'lib/naxus_bootstrap{suffix}.o').exists()
    bridge = copy / 'runtime/naxus_llvm.c'
    archive = copy / f'lib/libnaxus_sha256{suffix}.a'
    env = dict(os.environ, NAXUS_SDK=str(copy))
    env.pop('NAXUS_BOOTSTRAP_TRACE', None)
    for name, code in [
        ('plain', 'class App { run() { return 0.0; } }'),
        ('args', """import { Process } from '@naxus/process/process';
class App { constructor(private p: Process) {} run() { console.log(this.p.args().length()); return 0.0; } }"""),
        ('io', """import { Files } from '@naxus/io/files';
class App { constructor(private f: Files) {} run() { console.log(this.f.readText("input")); return 0.0; } }"""),
    ]:
        app = work / name
        (app / 'src').mkdir(parents=True)
        (app / 'naxus.toml').write_text(f'name="{name}"\nversion="1.0.0"\n')
        (app / 'src/main.nx').write_text(code)
        (app / 'input').write_text('ok')
        exe = app / 'out' / mode / name

        def build():
            return subprocess.check_output([copy / 'bin/naxus', 'build', *flags, '--explain-cache'],
                                           cwd=app, text=True, env=env, timeout=60)

        assert 'executable cache miss' in build()
        body = exe.read_bytes()
        symbols = subprocess.check_output(['nm', exe], text=True)
        assert not re.search(r'_nx_(?:bootstrap_|daemon_main|llvm_|sys_|path_kind|sha256_)', symbols), name
        assert subprocess.check_output([exe], cwd=app) == {'plain': b'', 'args': b'0\n', 'io': b'ok\n'}[name]
        initial = build()
        reusable = 'executable cache hit' in initial
        if not reusable:
            assert not (app / '.naxus/cache/self' / ('native-' + mode)).exists(), initial
        previous = exe.stat().st_ino

        def unchanged(file):
            report = build()
            assert 'IR cache hit' in report, (file, report)
            assert ('executable cache hit' in report) == reusable, (file, report)
            assert exe.read_bytes() == body, file
            if reusable:
                assert exe.stat().st_ino == previous, file

        # Check content changes as well as absence. A cache key could skip
        # missing files but still fingerprint every tool that is installed.
        for file in (bridge, copy / 'lib/naxus-hmr.js', copy / 'lib/migrate/migration-project.nx'):
            original = file.read_bytes()
            try:
                file.write_bytes(original + b'\n')
                unchanged(file)
            finally:
                file.write_bytes(original)
        units = ('entries', 'environment', 'child', 'lines', 'temporary', 'transfer',
                 'words', 'batch', 'streams', 'scratch', 'metadata', 'verified',
                 'jobs', 'pipes', 'interrupt', 'capture', 'clock', 'loopback')
        for file in (bridge, copy / 'bin/naxus-debug', archive, *(copy / f'lib/libnaxus_{u}{suffix}.a' for u in units)):
            saved = file.with_suffix('.saved')
            file.rename(saved)
            try:
                unchanged(file)
            finally:
                saved.rename(file)

        # Tracing disables executable reuse. Keep it outside the cache probe.
        out = app / 'direct'
        result = subprocess.run([copy / 'bin/naxus-compiler', 'build', app / 'src/main.nx', copy, out, *flags],
                                cwd=app, text=True, capture_output=True, check=True, timeout=60,
                                env=dict(env, NAXUS_BOOTSTRAP_TRACE='1'))
        link, = [line.split('\t') for line in result.stderr.splitlines() if line.startswith('link\t')]
        inputs = link[link.index(str(out / 'main.o')) + 1:link.index('-o')]
        groups = ['core'] if name == 'plain' else ['core', 'host']
        assert inputs == [str(copy / f'lib/libnaxus_{group}{suffix}.a') for group in groups], link
        assert not re.search(r'@nx_(?:bootstrap_|daemon_main|llvm_|sys_)', (out / 'main.ll').read_text()), name
        assert (out / 'naxus').read_bytes() == body, name
        print(mode, name, 'cache reuse' if reusable else 'cache disabled by toolchain', len(body))


IMPORTS = """import { FileInfo } from '@naxus/io/file-info';
import { Sha256 } from '@naxus/io/sha256';
"""

PROGRAM = IMPORTS + """import { Process } from '@naxus/process/process';
class App {
  constructor(private info: FileInfo, private sha: Sha256, private process: Process) {}
  run() {
    let args = this.process.args();
    let name = args[0];
    if (this.info.isFile(name)) { console.log("file"); }
    if (this.info.isDirectory(name)) { console.log("directory"); }
    let digest = this.sha.file(name);
    let other = this.sha.text("abc");
    console.log("file=" + digest);
    console.log("text=" + other);
    return 0.0;
  }
}
"""


def check_files(work, run, build):
    entry = work / 'main.nx'
    entry.write_text(IMPORTS + """class App {
  constructor(private info: FileInfo, private sha: Sha256) {}
  unused(): string { return this.sha.file("unused"); }
  run() {
    if (false) { if (this.info.isFile("unused")) { console.log(this.sha.text("unused")); } }
    console.log("ok");
    return 0.0;
  }
}""")
    dead = build('unused-files', entry)
    assert run(dead).stdout == 'ok\n'
    assert dead.read_bytes() == (work / 'plain/naxus').read_bytes()
    entry.write_text(IMPORTS + """class App {
  constructor(private info: FileInfo) {}
  run() {
    if (this.info.isDirectory(".")) { return 0.0; }
    return 1.0;
  }
}""")
    run(build('kind-only', entry))
    entry.write_text(IMPORTS + """import { Files } from '@naxus/io/files';
class App {
  constructor(private sha: Sha256, private files: Files) {}
  run() {
    console.log(this.sha.text(this.files.readText("input")));
    return 0.0;
  }
}""")
    text = build('text-only', entry)
    for data in (b'', '海\0a\r\n'.encode()):
        (work / 'input').write_bytes(data)
        assert run(text, cwd=work).stdout == sha256(data).hexdigest() + '\n'
    entry.write_text(PROGRAM)
    exe = build('metadata', entry)
    file = work / '海'
    link = work / 'link'
    link.symlink_to(file)
    os.mkfifo(work / 'pipe')

    def check(path, prefix='', data=None):
        expected = '' if data is None else sha256(data).hexdigest()
        result = run(exe, str(path))
        assert result.stdout == f"{prefix}file={expected}\ntext={sha256(b'abc').hexdigest()}\n", result

    check(work, 'directory\n')
    check(file)
    check(link)
    check(work / 'pipe')
    for data in (b'', b'abc', b'a\x00b', '海\r\n'.encode(), bytes(range(256)) * 257):
        file.write_bytes(data)
        check(file, 'file\n', data)
    check(link)
    if os.geteuid() != 0:
        file.chmod(0)
        try:
            check(file, 'file\n')
        finally:
            file.chmod(0o600)
    print('File types, symlinks, missing/unreadable, SHA-256 and unused imports OK')


def check_source(sdk, work, run, flags):
    # Exercise the source-only link plan without the tool implementation.
    local = work / 'source-sdk'
    (local / 'lib').mkdir(parents=True)
    (local / 'lib/libnaxus_llvm.dylib').symlink_to(sdk / 'lib/libnaxus_llvm.dylib')
    (local / 'packages').symlink_to(sdk / 'packages')
    shutil.copytree(sdk / 'runtime', local / 'runtime',
                    ignore=shutil.ignore_patterns('naxus_bootstrap.c', 'naxus_driver.h'))
    for name, entry in [('metadata', work / 'main.nx'), ('history', work / 'history-project/main.nx')]:
        out = work / ('source-' + name)
        p = run(sdk / 'bin/naxus-compiler', 'build', entry, local, out, *flags)
        for unit in ('file_kind', 'sha256'):
            assert p.stderr.count('/naxus_' + unit + '.c') == 1, p
        assert 'naxus_bootstrap' not in p.stderr, p
        args = [str(work / '海')] if name == 'metadata' else []
        expected = run(work / name / 'naxus', *args, cwd=entry.parent)
        assert run(out / 'naxus', *args, cwd=entry.parent).stdout == expected.stdout
    print('Source-only file operations and history without the tool bridge OK')
