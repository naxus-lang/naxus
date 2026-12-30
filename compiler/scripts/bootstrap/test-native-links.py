"""Exercise manifest-driven native links with the public macOS SDK."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import shutil
import subprocess
import sys

CONFIG = 'name="demo"\nversion="1"\ntype="application"\n'
MODULE = 'name="tools"\nversion="1"\ntype="module"\n'
TARGETS = '[target.native]\nsrc="native"\n[target.js]\nsrc="browser"\n'
LINKS = '[target.native.links]\n'
DECL = '"c/size-ffi.nx"="iconv"\n'
IMPORT = "import { strlen } from 'tools/c/size-ffi';\n"
FFI = 'extern "C" function strlen(s: CStr): CSize;\n'
USED = '''size(): int { return int(strlen("日本")); }
  both(): int { return this.size() + this.size(); }
  run() { console.log(this.both()); return 0.0; }'''


def verify(root, sdk):
    env = dict(os.environ, NAXUS_SDK=str(sdk), NAXUS_BOOTSTRAP_TRACE='1')
    cli = sdk / 'bin/naxus'
    app = root / 'demo'
    module = root / 'tools'
    app.mkdir()
    (module / 'native/c').mkdir(parents=True)
    (module / 'browser').mkdir()
    (root / 'naxus.workspace.toml').write_text('[packages]\ndemo="demo"\ntools="tools"\n')
    config = app / 'naxus.toml'
    manifest = module / 'naxus.toml'
    ffi = module / 'native/c/size-ffi.nx'
    entry = app / 'main.nx'
    exe = root / '.naxus/out/demo/debug/demo'
    deps = '[dependencies]\ntools="workspace:tools"\n'
    config.write_text(CONFIG + deps)
    manifest.write_text(MODULE + TARGETS + LINKS + DECL)
    ffi.write_text(FFI)

    def run(*args, error=None, cwd=root, traced=True):
        current = env.copy()
        # The linker disables executable reuse when link tracing is enabled.
        if not traced:
            current.pop('NAXUS_BOOTSTRAP_TRACE', None)
        p = subprocess.run(args, cwd=cwd, env=current, text=True, capture_output=True, timeout=60)
        if error is None:
            assert p.returncode == 0, (args, p)
        else:
            assert p.returncode > 0 and error in p.stdout + p.stderr, (error, args, p)
        return p

    def build(*flags, error=None, traced=True):
        return run(cli, '--package', 'demo', 'build', '--explain-cache', *flags, error=error, traced=traced)

    def trace(p, count):
        links = [s.split('\t') for s in p.stderr.splitlines() if s.startswith('link\t')]
        assert len(links) == 1 and links[0].count('-liconv') == count, p
        assert '-lpq' not in links[0] and '-lcrypto' not in links[0], links

    def program(methods, imports=IMPORT):
        entry.write_text(imports + 'class App { ' + methods + ' }\n')

    program(USED)
    for profile, flags in [('debug', ()), ('release', ('--release',))]:
        trace(build(*flags), 1)
        second = build(*flags)
        trace(second, 1)
        assert 'IR cache hit' in second.stdout
        assert 'executable cache miss' in build(*flags, traced=False).stdout
        assert run(exe.parents[1]/profile/'demo').stdout == '12\n'
    print('workspace, nested calls, profiles and IR cache OK')

    # Two distinct declaration files share a library. Calls reached via
    # relative module imports retain their original declaration path.
    (module / 'native/reader.nx').write_text("""import { strlen } from './c/size-ffi.nx';
class Reader { length(): int { return int(strlen("123")); } }""")
    (module / 'native/c/other-ffi.nx').write_text('extern "C" function getpid(): CInt;')
    manifest.write_text(MODULE + TARGETS + LINKS + DECL + '"c/other-ffi.nx"="iconv"\n')
    entry.write_text("""import { Reader } from 'tools/reader';
import { getpid } from 'tools/c/other-ffi';
class App {
  constructor(private reader: Reader) {}
  run() { if (int(getpid()) < 1) { return 1.0; } console.log(this.reader.length()); return 0.0; }
}""")
    trace(build(), 1)
    assert run(exe).stdout == '3\n'
    entry.write_text("""import { Reader } from 'tools/reader';
class App {
  constructor(private reader: Reader) {}
  run() { console.log(this.reader.length()); return 0.0; }
}""")
    trace(build(), 1)
    assert run(exe).stdout == '3\n'
    print('relative imports and library deduplication OK')

    program(USED)
    manifest.write_text(MODULE + TARGETS)
    trace(build(), 0)
    assert 'executable cache miss' in build(traced=False).stdout
    assert 'executable cache hit' in build(traced=False).stdout
    manifest.write_text(MODULE + TARGETS + LINKS + DECL)
    trace(build(), 1)
    pristine = exe.read_bytes()
    # Use a private SDK copy. A manifest cannot add to its allowlist,
    # and changing the SDK must take effect even on an IR cache hit.
    with TemporaryDirectory() as path:
        local = Path(path).resolve() / 'sdk'
        shutil.copytree(sdk, local)
        names = local / 'runtime/naxus_libraries.txt'
        saved = names.read_text()
        saved_cli = cli
        cli = local / 'bin/naxus'
        env['NAXUS_SDK'] = str(local)
        trace(build(), 1)
        for text in ('', 'iconvX\n', 'iconv ../invalid header.h\n'):
            names.write_text(text)
            failed = build(error='native link failed')
            assert 'iconv' in failed.stdout and 'link\t' not in failed.stderr, failed
            assert exe.read_bytes() == pristine
        names.write_text(saved)
        trace(build(), 1)
        cli = saved_cli
        env['NAXUS_SDK'] = str(sdk)
    manifest.write_text(MODULE + TARGETS + LINKS + DECL.replace('iconv', 'unavailable'))
    bad = build(error='native link failed')
    assert 'unavailable' in bad.stdout + bad.stderr and 'link\t' not in bad.stderr
    assert exe.read_bytes() == pristine
    manifest.write_text(MODULE + TARGETS + LINKS + DECL)
    trace(build(), 1)
    assert run(exe).stdout == '12\n'
    print('manifest-only edit, failed link, preserved output and recovery OK')

    for body in ['run() { return 0.0; }',
                 'dead(): int { return int(strlen("x")); } run() { return 0.0; }',
                 'run() { if (false) { console.log(int(strlen("x"))); } return 0.0; }']:
        program(body)
        trace(build(), 0)
        assert run(exe).returncode == 0
        build(traced=False)
        assert 'executable cache hit' in build(traced=False).stdout
    program('run() { if (false) { let n = strlen(12); } return 0.0; }')
    build(error='C argument type mismatch')
    # A matching symbol or basename in the application conveys no dependency.
    (app/'size-ffi.nx').write_text(FFI)
    program(USED, "import { strlen } from './size-ffi.nx';\n")
    trace(build(), 0)
    print('unused imports, unreachable methods, constant branches, checked dead code and local names OK')

    program(USED)
    for bad in ['../size-ffi.nx', '/tmp/size-ffi.nx', 'c//size-ffi.nx', 'c/not-ffi.c',
                'c/./size-ffi.nx', 'c/size.nx']:
        manifest.write_text(MODULE + TARGETS + LINKS + DECL.replace('c/size-ffi.nx', bad))
        build(error='invalid workspace')
    for bad in ['-liconv', '-Wl,x', 'iconv|-lpq', 'iconv x', 'lib.a', '/tmp/x', '']:
        manifest.write_text(MODULE + TARGETS + LINKS + DECL.replace('iconv', bad))
        build(error='invalid workspace')
    for bad in [TARGETS + LINKS + DECL * 2, LINKS + DECL, TARGETS + '[target.js.links]\n' + DECL]:
        manifest.write_text(MODULE + bad)
        build(error='invalid workspace')
    manifest.write_text(MODULE + TARGETS + LINKS + DECL)
    saved = root / 'original-ffi.nx'
    ffi.rename(saved)
    build(error='NX2616')
    ffi.symlink_to(saved)
    build(error='NX2616')
    ffi.unlink()
    saved.rename(ffi)
    config.write_text(CONFIG + '[target.native]\nsrc="."\n' + LINKS + DECL)
    build(error='invalid workspace')
    print('invalid paths, symlink, absent source, options, duplicate entries and targets rejected')

    config.write_text(CONFIG + 'target="js"\n' + deps)
    (module/'browser/reader.nx').write_text('class Reader { length(): int { return 7; } }')
    entry.write_text("""import { Reader } from 'tools/reader';
class App {
  constructor(private reader: Reader) {}
  run() { console.log(this.reader.length()); return 0.0; }
}""")
    js = run(cli, '--package', 'demo', 'build')
    assert 'link\t' not in js.stderr
    code = (exe.parent/'main.mjs').read_text()
    assert all(token not in code for token in ['iconv', 'libpq', 'size-ffi', 'strlen'])
    assert run('node', exe.parent/'main.mjs').stdout == '7\n'
    print('browser build and execution isolated from native links')

    # Test an installed package without a workspace or any registry access.
    with TemporaryDirectory() as temp:
        project = Path(temp).resolve()
        package = project / '.naxus/packages/tools/1.0.0'
        (package / 'native/c').mkdir(parents=True)
        (package / 'naxus.toml').write_text(MODULE.replace('"1"', '"1.0.0"') + TARGETS + LINKS + DECL)
        (package / 'native/c/size-ffi.nx').write_text(FFI)
        (project / 'naxus.toml').write_text(CONFIG + '[dependencies]\ntools="1.0.0"\n')
        (project / 'src').mkdir()
        (project / 'src/main.nx').write_text(IMPORT + 'class App { ' + USED + ' }\n')
        # A declared source root must exist. Neither it nor the other
        # target can hide a partial generated distribution.
        native = package / 'native'
        native.rename(package / 'unlisted')
        run(cli, 'install', cwd=project, error='missing public definition and sources')
        assert not (project / 'naxus.lock').exists()
        (package / 'unlisted').rename(native)
        receipt = package / 'tools.nxi.inputs'
        receipt.write_text('orphan\n')
        run(cli, 'install', cwd=project, error='missing or invalid public definition')
        assert not (project / 'naxus.lock').exists()
        receipt.unlink()
        run(cli, 'install', cwd=project)
        assert 'tools 1.0.0 ' in (project / 'naxus.lock').read_text()
        run(cli, 'compile', 'src/main.nx', '--no-extern', '-o', 'denied.ll', cwd=project, error='extern disabled')
        assert not (project / 'denied.ll').exists()
        trace(run(cli, 'build', cwd=project), 1)
        assert run(project / 'out/debug/demo', cwd=project).stdout == '12\n'
        (project / 'src/size.test.nx').write_text(IMPORT + """import { Test, Expect } from '@naxus/test';
class SizeTest {
  @Test("use the installed C declaration")
  length() { Expect.equal(int(strlen("日本")), 6); }
}
""")
        checked = run(cli, 'test', '--coverage', cwd=project)
        assert '1 passed' in checked.stdout, checked
        print('locked offline package, build and test coverage OK')

    with TemporaryDirectory() as temp:
        project = Path(temp).resolve()
        package = project / '.naxus/packages/tools/1.0.0'
        (package / 'browser').mkdir(parents=True)
        (package / 'naxus.toml').write_text(MODULE.replace('"1"', '"1.0.0"') + TARGETS)
        (package / 'browser/reader.nx').write_text((module / 'browser/reader.nx').read_text())
        (project / 'naxus.toml').write_text(CONFIG + 'target="js"\n[dependencies]\ntools="1.0.0"\n')
        (project / 'src').mkdir()
        (project / 'src/main.nx').write_text(entry.read_text())
        run(cli, 'install', cwd=project)
        result = run(cli, 'build', cwd=project)
        assert 'link\t' not in result.stderr
        assert run('node', project / 'out/debug/main.mjs', cwd=project).stdout == '7\n'
        print('offline JS source root independent of Native OK')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions must be enabled')
    with TemporaryDirectory() as tmp:
        verify(Path(tmp).resolve(), Path(sys.argv[1]).resolve())
