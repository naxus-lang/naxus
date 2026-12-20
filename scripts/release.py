"""Prepare release notes offline. Only the tag workflow may create a draft."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile

import release_privacy

REPO = 'naxus-lang/naxus-compiler'
ROOT = Path(__file__).resolve().parents[1]
NUMBER = r'(?:0|[1-9][0-9]*)'
TAG = rf'v{NUMBER}\.{NUMBER}\.{NUMBER}-(?:preview|alpha)\.[1-9][0-9]*'


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def prepare(tag, sha, archive, exe):
    require(re.fullmatch(TAG, tag), 'Invalid prerelease tag')
    version = tag[1:]
    require(archive.name == f'naxus-{version}-macos-arm64.tar.gz', 'Tag/version mismatch')
    checksum = archive.with_suffix('.gz.sha256')
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    require(checksum.read_bytes() == f'{digest}  {archive.name}\n'.encode(), 'Invalid SHA-256')
    with tarfile.open(archive, 'r:gz') as sdk:
        require(sdk.extractfile('bin/naxus').read() == exe.read_bytes(), 'Unexpected SDK binary')
        server = exe.with_name('naxus-lsp')
        require(sdk.extractfile('bin/naxus-lsp').read() == server.read_bytes(), 'Unexpected LSP binary')
        require(subprocess.check_output([server, '--version'], text=True).strip() == f'naxus-lsp {version}',
                'LSP version mismatch')
    editor = ROOT.parent / 'naxus-lsp/editors/vscode'
    extension_version = json.loads((editor/'package.json').read_text())['version']
    vsix = archive.parent / f'naxus-{extension_version}.vsix'
    vsix_sum = vsix.with_suffix('.vsix.sha256')
    vsix_digest = hashlib.sha256(vsix.read_bytes()).hexdigest()
    require(vsix_sum.read_bytes() == f'{vsix_digest}  {vsix.name}\n'.encode(), 'Invalid VSIX SHA-256')
    require(vsix.read_bytes() == (editor/vsix.name).read_bytes(), 'Unexpected VSIX')
    notes = f"""Naxus {version} for Apple Silicon macOS (prerelease).

Use an activated mise shell with Xcode Command Line Tools. The first command
sets the global version. Run in a fresh working directory.

```sh
mise use -g "github:{REPO}[bin_path=bin,prerelease=true,asset_pattern={archive.name},checksum=sha256:{digest}]@{version}"
naxus --version
naxus-lsp --version
naxus doctor
naxus new hello
cd hello
naxus check
naxus test --all
naxus run
cd ..
naxus new my-api --template http
cd my-api
naxus test --all
```

To try the HTTP API, start `naxus run` inside `my-api`, then request
`curl -fsS http://127.0.0.1:8080/api/health` in another terminal. Expect
`ok`. Press Ctrl+C to stop the server.

In VS Code or Cursor, use **Extensions → Install from VSIX…** and select
`{vsix.name}` from this release. Open the trusted project folder and a
`.nx` file. The extension uses the language server in the mise SDK.

SHA-256 of `{archive.name}` is `{digest}`.
SHA-256 of `{vsix.name}` is `{vsix_digest}`.

See the [README at this commit](https://github.com/{REPO}/blob/{sha}/README.md)
for optional dependencies and limitations. Bursts of 256 simultaneous HTTP
connections may fail intermittently.
"""
    return [archive, checksum, vsix, vsix_sum], notes


def gh(*args, **options):
    return subprocess.check_output(['gh', *args], **options)


def draft(tag, sha, files, notes, env, run=gh):
    require(env.get('GITHUB_ACTIONS') == 'true' and env.get('GITHUB_EVENT_NAME') == 'push'
            and env.get('GITHUB_REPOSITORY') == REPO and env.get('GITHUB_SHA') == sha
            and env.get('GITHUB_REF') == 'refs/tags/' + tag and env.get('GH_TOKEN'),
            'Draft creation requires the release tag workflow')
    api = f'repos/{REPO}'

    def matching():
        pages = json.loads(run('api', '--paginate', '--slurp', api + '/releases'))
        return [item for page in pages for item in page if item['tag_name'] == tag]

    require(not matching(), 'Release or draft already exists. Inspect it manually.')
    remote = json.loads(run('api', f'{api}/commits/{tag}'))
    require(remote['sha'] == sha, 'Remote tag moved')
    run('release', 'create', tag, *map(str, files), '--repo', REPO, '--verify-tag',
        '--draft', '--prerelease', '--latest=false', '--title', f'Naxus {tag}',
        '--notes-file', '-', input=notes.encode())
    releases = matching()
    require(len(releases) == 1 and releases[0]['draft'] and releases[0]['prerelease'],
            'Inspect draft status manually')
    assets = releases[0]['assets']
    require(sorted(a['name'] for a in assets) == sorted(f.name for f in files),
            'Unexpected draft assets')
    for asset in assets:
        data = run('api', f"{api}/releases/assets/{asset['id']}",
                   '-H', 'Accept: application/octet-stream')
        require(data == next(f for f in files if f.name == asset['name']).read_bytes(),
                'Uploaded file differs from tested file')
    print(releases[0]['html_url'])


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--draft', action='store_true')
    args = parser.parse_args()
    os.chdir(ROOT)
    exe = Path('out/sdk-target/release/naxus')
    version = subprocess.check_output([exe, '--version'], text=True).strip().removeprefix('naxus ')
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    ref = os.environ.get('GITHUB_REF', '')
    tag = ref[10:] if ref.startswith('refs/tags/') else 'v' + version
    archive = Path('out/dist') / f'naxus-{version}-macos-arm64.tar.gz'
    files, notes = prepare(tag, sha, archive, exe)
    release_privacy.check_history(ROOT)
    release_privacy.check_history(ROOT.parent / 'naxus-lsp')
    release_privacy.check_assets(files[0], files[2])
    release_privacy.check_data(notes.encode(), 'release notes')
    if args.draft:
        draft(tag, sha, files, notes, os.environ)
    else:
        print(notes)


if __name__ == '__main__':
    main()
