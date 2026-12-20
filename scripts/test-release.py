"""Offline release checks against the SDK built by package-mise."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import release
import release_privacy

os.chdir(release.ROOT)
EXE = Path('out/sdk-target/release/naxus')
VERSION = subprocess.check_output([EXE, '--version'], text=True).split()[1]
ARCHIVE = Path('out/dist') / f'naxus-{VERSION}-macos-arm64.tar.gz'
TAG = 'v' + VERSION
SHA = 'a' * 40


class PrivacyTests(unittest.TestCase):
    def test_author_and_committer(self):
        private = b'user@example.com'
        public = b'42+sample@users.noreply.github.com'
        for author, committer in ((public, private), (private, public)):
            record = b'\0'.join([SHA.encode(), author, committer, b'message', b''])
            with patch('subprocess.check_output', return_value=record):
                with self.assertRaisesRegex(SystemExit, 'attribution') as error:
                    release_privacy.check_history(release.ROOT)
            self.assertNotIn('example.com', str(error.exception))

    def test_paths_and_email(self):
        address = b'example@' + b'gmail.com'
        for data in (address, b'/Users' + b'/example/src', b'C:\\Users\\example\\src'):
            with self.assertRaises(SystemExit) as error:
                release_privacy.check_data(data, 'archive')
            self.assertNotIn('example', str(error.exception))
        release_privacy.check_data(address, 'license', attribution=True)

    def test_packed_extension(self):
        with tempfile.TemporaryDirectory() as folder:
            vsix = Path(folder) / 'extension.vsix'
            with zipfile.ZipFile(vsix, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr('extension/out/extension.js', b'/home' + b'/example/src')
            with self.assertRaisesRegex(SystemExit, 'path in VSIX'):
                release_privacy.check_assets(ARCHIVE, vsix)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.files, self.notes = release.prepare(TAG, SHA, ARCHIVE, EXE)
        self.env = dict(GITHUB_ACTIONS='true', GITHUB_EVENT_NAME='push',
                        GITHUB_REPOSITORY=release.REPO, GITHUB_SHA=SHA,
                        GITHUB_REF='refs/tags/' + TAG, GH_TOKEN='mock')
        self.item = dict(tag_name=TAG, draft=True, prerelease=True, html_url='mock',
                         assets=[dict(name=f.name, id=i) for i, f in enumerate(self.files)])

    def simulate(self, *responses):
        run = Mock(side_effect=responses)
        release.draft(TAG, SHA, self.files, self.notes, self.env, run)
        return run

    def test_draft(self):
        run = self.simulate(b'[[]]', json.dumps(dict(sha=SHA)), b'',
                            json.dumps([[], [self.item]]), *(f.read_bytes() for f in self.files))
        create = run.call_args_list[2]
        self.assertEqual(create.args[:3 + len(self.files)], ('release', 'create', TAG, *map(str, self.files)))
        for option in ['--draft', '--prerelease', '--latest=false', '--verify-tag']:
            self.assertIn(option, create.args)
        self.assertEqual(create.kwargs['input'], self.notes.encode())
        self.assertIn('checksum=sha256:' + self.files[1].read_text().split()[0], self.notes)
        self.assertIn('asset_pattern=' + ARCHIVE.name, self.notes)

        self.assertEqual(len(self.files), 4)
        self.assertIn(self.files[2].name, self.notes)
        self.assertIn(self.files[3].read_text().split()[0], self.notes)

    def test_modified_vsix(self):
        with tempfile.TemporaryDirectory() as folder:
            for file in self.files:
                if file.suffix == '.vsix':
                    (Path(folder)/file.name).write_bytes(b'changed')
                else:
                    (Path(folder)/file.name).symlink_to(file.resolve())
            with self.assertRaisesRegex(SystemExit, 'VSIX SHA-256'):
                release.prepare(TAG, SHA, Path(folder)/ARCHIVE.name, EXE)

    def test_tag(self):
        for tag in ['v0.1.0', 'v0.1.0-beta.1', TAG + 'x', 'v01.0.0-alpha.1', TAG + '0']:
            with self.assertRaises(SystemExit):
                release.prepare(tag, SHA, ARCHIVE, EXE)
        for tag in ['v0.0.1-preview.1', 'v0.1.0-alpha.1']:
            self.assertRegex(tag, '^' + release.TAG + '$')

    def test_checksum(self):
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / ARCHIVE.name
            copy.write_bytes(b'changed')
            copy.with_suffix('.gz.sha256').write_bytes(self.files[1].read_bytes())
            with self.assertRaisesRegex(SystemExit, 'SHA-256'):
                release.prepare(TAG, SHA, copy, EXE)

    def test_context(self):
        for key in self.env:
            with self.subTest(key=key), self.assertRaises(SystemExit):
                release.draft(TAG, SHA, self.files, self.notes, dict(self.env, **{key: ''}), Mock(side_effect=[]))

    def test_existing_or_moved(self):
        with self.assertRaisesRegex(SystemExit, 'already exists'):
            self.simulate(json.dumps([[], [self.item]]))
        with self.assertRaisesRegex(SystemExit, 'moved'):
            self.simulate(b'[[]]', b'{"sha":"other"}')

    def test_bad_upload(self):
        for change in [dict(draft=False), dict(prerelease=False), dict(assets=[]), {}]:
            with self.subTest(change=change), self.assertRaises(SystemExit):
                self.simulate(b'[[]]', json.dumps(dict(sha=SHA)), b'',
                              json.dumps([[dict(self.item, **change)]]), b'changed')


if __name__ == '__main__':
    unittest.main()
