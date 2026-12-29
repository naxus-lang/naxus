"""Execute M24 on Linux arm64. Send only selected sources and objects, no host mounts."""
from pathlib import Path
import runpy
import shlex
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from split_build import runtime_links

root = Path.cwd()
with TemporaryDirectory() as tmp:
    archive = Path(tmp)/'linux.tar'
    commands = [
        'test "$(uname -m)" = aarch64',
        'apk add --no-cache gcc musl-dev openssl openssl-dev python3 postgresql17 postgresql17-client libpq-dev >/dev/null',
        'tar xf -',
    ]
    files = set(Path('runtime').glob('*.h'))
    files.update(map(Path, ['runtime/naxus_rt.c', 'runtime/naxus_legacy_prefix.c',
                            'scripts/test-web.py', 'scripts/test-web-pg.py',
                            'scripts/test-web-tls.py']))
    with tarfile.open(archive, 'w') as tar:
        tls = runpy.run_path('scripts/test-web-tls.py')
        entries = {'web': 'examples/web/main.nx', 'web-pg': 'examples/web-pg/main.nx',
                   'tls': tls['prepare'](Path(tmp), '/tmp/cert.pem', '/tmp/key.pem')}
        for example, entry in entries.items():
            ir = Path(tmp)/(example+'.ll')
            obj = ir.with_suffix('.o')
            subprocess.run(['target/debug/naxus', 'compile', entry, '-o', ir], check=True)
            subprocess.run(['clang', '--target=aarch64-linux-musl', '-O2', '-c', ir, '-o', obj], check=True)
            tar.add(obj, obj.name)
            links = []
            for item in runtime_links([ir]):
                if isinstance(item, Path):
                    item = item.relative_to(root)
                    files.add(item)
                elif item.startswith(('-I', '-L')):
                    continue
                links.append(str(item))
            commands.append('gcc -O2 -I"$(pg_config --includedir)" ' + shlex.join([obj.name, *links, '-lm', '-o', example]))
        for file in sorted(files):
            tar.add(file)
    commands += [
        'timeout 40 python3 -B scripts/test-web.py ./web',
        shlex.join(['timeout', '40', 'python3', '-B', '-c',
                    "import runpy; from pathlib import Path; "
                    "runpy.run_path('scripts/test-web-tls.py')['verify']("
                    "'./tls', Path('cert.pem'), Path('key.pem'))"]),
        'pg_config --version',
        "timeout 60 su -s /bin/sh postgres -c 'python3 -B scripts/test-web-pg.py ./web-pg'",
    ]
    with archive.open('rb') as stream:
        subprocess.run(['docker', 'run', '--pull=never', '--platform=linux/arm64', '--rm', '-i',
                        '--tmpfs', '/tmp:exec,mode=1777', '-w', '/tmp', 'alpine:3.22',
                        'sh', '-ec', '\n'.join(commands)], stdin=stream, check=True)
