"""Check distributable contents without printing matched private values."""
from pathlib import Path
import re
import subprocess
import tarfile
import zipfile


HOME_PATH = re.compile(rb'/(?:Users|home)/[^/\s]+/|[A-Za-z]:\\Users\\[^\\\s]+\\')
PERSONAL_EMAIL = re.compile(rb'@(?:gmail|googlemail)\.com\b', re.I)


def check_data(data, kind, *, attribution=False):
    if HOME_PATH.search(data) or str(Path.home()).encode() + b'/' in data:
        raise SystemExit(f'Local home path in {kind}')
    # Preserve upstream copyright notices, including their contact addresses.
    if not attribution and b'@' in data and PERSONAL_EMAIL.search(data):
        raise SystemExit(f'Personal email in {kind}')


def check_history(root):
    # Inspect only the published ancestry, never private local branches.
    records = subprocess.check_output(
        ['git', 'log', '--no-show-signature', '--format=%H%x00%ae%x00%ce%x00%B', '-z', 'HEAD'],
        cwd=root,
    ).split(b'\0')
    for i in range(0, len(records) - 1, 4):
        rev, author, committer, message = records[i:i + 4]
        kind = 'commit ' + rev[:10].decode()
        for address in (author, committer):
            if address != b'noreply@github.com' and not address.endswith(b'@users.noreply.github.com'):
                raise SystemExit(f'Check attribution email in {kind}')
        check_data(message, kind)


def check_assets(archive, vsix):
    with tarfile.open(archive, 'r:gz') as sdk:
        for member in sdk:
            if not member.isfile() or member.uname or member.gname or member.uid or member.gid:
                raise SystemExit('Unexpected SDK owner or entry type')
            check_data(member.name.encode(), 'SDK filename')
            check_data(sdk.extractfile(member).read(), 'SDK',
                       attribution=member.name.startswith('licenses/'))
    with zipfile.ZipFile(vsix) as extension:
        check_data(extension.comment, 'VSIX comment')
        for entry in extension.infolist():
            check_data(entry.filename.encode() + entry.comment, 'VSIX metadata')
            check_data(extension.read(entry), 'VSIX',
                       attribution=entry.filename == 'extension/out/THIRD_PARTY.txt')
