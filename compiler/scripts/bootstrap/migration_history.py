"""Exercise the installed MigrationProject without opening any DB connection."""
from hashlib import sha256
import os
import shutil

ENTRY = """import { MigrationProject } from './migration-project.nx';
import { MigrationVersion } from '@naxus/migration/migration-version';
import { MigrationFile } from '@naxus/migration/migration-file';
import { MigrationErrors } from './migration-errors.nx';
import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Process } from '@naxus/process/process';

class App {
  constructor(private project: MigrationProject, private errors: MigrationErrors, private process: Process) {}

  @UseInterceptor(MigrationErrors)
  run() {
    let pins = new List<MigrationVersion> {};
    let files = new List<MigrationFile> {};
    let result = this.project.load(pins, files);
    if (result != "") { console.log(result); return 1.0; }
    if (this.process.args().length() > 0) {
      let lines = new List<string> {};
      lines.add("CREATE TABLE 海 (id integer);");
      console.log(this.project.draft("v1", pins, lines));
    }
    for (let i = 0; i < pins.length(); i = i + 1) {
      console.log(pins[i].sha256);
      console.log(files[i].sql);
    }
    return 0.0;
  }
}
"""


def check_history(sdk, work, run, build, cli=None):
    project = work / 'history-project'
    shutil.copytree(sdk / 'lib/migrate', project)
    main = project / 'main.nx'
    main.write_text(ENTRY)
    exe = build('history', main)
    folder = project / 'migrations'
    folder.mkdir()
    versions = folder / 'versions'
    approved = folder / 'approved'
    drafts = folder / 'drafts'

    def reject(message, code=1):
        for cmd in [(exe,), *([(cli, 'migrate', 'status')] if cli else [])]:
            p = run(*cmd, cwd=project, code=code)
            assert p.stdout.strip() == message, p

    reject('history-missing')
    approved.write_bytes(b'')
    versions.touch()
    reject('history-missing')
    versions.unlink()
    versions.mkdir()
    drafts.mkdir()
    versions.rename(folder / 'other')
    versions.symlink_to('other')
    reject('history-missing')
    versions.unlink()
    (folder / 'other').rename(versions)
    approved.unlink()
    approved.mkdir()
    reject('history-missing')
    approved.rmdir()
    approved.symlink_to('empty')
    (folder / 'empty').touch()
    reject('history-missing')
    approved.unlink()
    approved.touch()
    assert run(exe, cwd=project).stdout == ''
    sql = 'CREATE TABLE 海 (id integer);\n'
    digest = sha256(sql.encode()).hexdigest()
    record = f'v1 - {digest} transaction\n'
    p = run(exe, 'draft', cwd=project)
    assert p.stdout == f'draft migrations/drafts/v1.sql\n{record}ok\n', p
    draft = drafts / 'v1.sql'
    assert draft.read_bytes() == sql.encode() and approved.read_bytes() == b''
    approved.write_text(record)
    reject('history-length')
    target = versions / 'v1.sql'
    target.symlink_to(draft)
    reject('history-missing')
    target.unlink()
    target.mkdir()
    reject('history-missing')
    target.rmdir()
    os.mkfifo(target)
    reject('history-missing')
    target.unlink()
    draft.rename(target)
    for bad, error in [('v1 -', 'history-format'), (record.replace('v1', '..'), 'history-version'),
                       (record.replace('transaction', 'other'), 'nontransactional'),
                       (record.replace(digest, ''), 'history-checksum')]:
        approved.write_text(bad)
        reject(error)
    approved.write_text(record)
    target.write_text(sql + '-- changed')
    reject('history-checksum')
    # readText removes a UTF-8 BOM. Each pin below matches just one
    # of the two inputs, so omitting either comparison fails this test.
    target.write_bytes(b'\xef\xbb\xbf' + sql.encode())
    reject('history-checksum')
    approved.write_text(record.replace(digest, sha256(target.read_bytes()).hexdigest()))
    reject('history-checksum')
    target.write_text(sql)
    approved.write_text(record)
    if os.geteuid() != 0:
        for file in (target, approved):
            file.chmod(0)
            try:
                reject('openText\n' + str(file.relative_to(project)), 2)
            finally:
                file.chmod(0o600)
    assert run(exe, cwd=project).stdout == digest + '\n' + sql + '\n'
    print('Migration draft, history, file bytes, decoded content and failure handling OK')
