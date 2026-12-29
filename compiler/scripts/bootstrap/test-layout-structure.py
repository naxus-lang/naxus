"""Guard the native storage contract separately from the public CLI regressions."""
from pathlib import Path
import re
import runpy

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1] / 'src'
dependencies = runpy.run_path(str(HERE / "test-analysis-structure.py"))["dependencies"]
CLI = 'cli/inspection.nx'
STORAGE = 'ir/value-storage.nx'
RECORD = 'semantic/layout/record-storage.nx'
MEASURE = 'semantic/layout/value-layout.nx'
TABLE = 'semantic/layout/layout-table.nx'
FORMAT = 'codegen/llvm/llvm-format.nx'
EMIT = 'codegen/llvm/record-emitter.nx'
QUERY = 'codegen/llvm/instruction-emitter.nx'


def check(files):
    for entry in (CLI, STORAGE, RECORD, MEASURE):
        closure = set(dependencies(files, entry))
        assert not any(p.startswith('codegen/') for p in closure), 'reverse dependency'
        if entry == CLI:
            assert {STORAGE, RECORD, MEASURE, TABLE} <= closure, 'common analysis'
    display = files[CLI]
    assert display.count('this.layouts.inspect(g, rows, fields)') == 1, 'common analysis'
    assert not re.search(r'\b(?:Member|Layouts|ValueStorage|LayoutTable|measure|round|width|bound)\b|'
                         r'["\'](?:u\d+|i\d+|f32|int|boolean|string|double|decimal|List:|Array:)|'
                         r'\.(?:typeName|plain|scalar|alignment)\s*\(', display), 'CLI rule'
    assert 'this.storage.record(members, i)' in files['semantic/body/layouts.nx'], 'checked stream'
    assert 'this.field(members, kind)' in files[RECORD], 'record storage'
    assert 'this.records.field(fields, name)' in files[MEASURE], 'record storage'
    assert 'this.storage.scalar(kind)' in files[RECORD], 'record storage'
    assert 'this.storage.scalar(name)' in files[FORMAT], 'scalar storage'
    for path in (FORMAT, MEASURE):
        assert 'this.storage.nested(code)' in files[path], 'nested storage'
    for path in (RECORD, EMIT):
        assert 'this.storage.list(code)' in files[path], 'list storage'
    assert 'this.storage.end(fields, i)' in files[EMIT], 'field order'
    assert 'let field = this.format.storageType(code);' in files[EMIT], 'field types'
    assert 'types = types + field;' in files[EMIT] and 'fields.codePointAt' not in files[EMIT], 'field types'
    queries = files[QUERY].split('if (layout) {')[1].split('if (op == "float int")')[0]
    assert 'this.format.layoutType(key, rows)' in queries, 'query type'
    assert 'this.format.id(v.right)' in queries and 'ptrtoint ptr getelementptr' in queries, 'independent LLVM'
    assert 'members[field].position' in files['semantic/body/body-operators.nx'], 'field order'
    assert 'this.storage.indirect(code)' in files[MEASURE] and 'this.storage.indirect(code)' in files[FORMAT], 'pointer ABI'
    assert 'pointerBytes: sizeOf<string>()' in files[MEASURE] and 'pointerAlign: alignOf<string>()' in files[MEASURE], 'pointer ABI'
    assert 'let prior = table.find(name)' in files[MEASURE] and 'if (prior >= 0) { return prior; }' in files[MEASURE], 'reuse'
    # A change in either consumer alone must fail, even when total byte
    # counts happen to coincide (e.g. float vs i32).
    for code, llvm, width in [('b', 'i1', 1), ('c', 'i8', 1), ('w', 'i32', 4),
                              ('f', 'float', 4), ('i', 'i64', 8), ('d', 'double', 8)]:
        assert f'if (code == "{code}") {{ return "{llvm}"; }}' in files[FORMAT], 'LLVM scalar'
        assert f'if (code == "{code}") {{ return this.save(name, {width},' in files[TABLE], 'ABI scalar'


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('assertions required')
    files = {str(p.relative_to(ROOT)): re.sub(r'//[^\n]*', '', p.read_text())
             for p in ROOT.rglob('*.nx') if not p.name.endswith('.test.nx')}
    check(files)
    for path, old, new, reason in [
        (CLI, 'let row = rows[i];', 'let row = rows[i]; if (row.name == "u8") { return 1; }', 'CLI rule'),
        (EMIT, 'this.format.storageType(code)', '"i64"', 'field types'),
        (QUERY, 'this.format.layoutType(key, rows)', '"ptr"', 'query type'),
        (QUERY, 'path = ty + ", ptr null, i32 0, i32 " + this.format.id(v.right)', 'path = ty', 'independent LLVM'),
        (FORMAT, 'code == "f") { return "float"', 'code == "f") { return "i32"', 'LLVM scalar'),
        (TABLE, 'code == "w") { return this.save(name, 4,', 'code == "w") { return this.save(name, 8,', 'ABI scalar'),
        (FORMAT, 'this.storage.nested(code)', 'code.startsWith("r")', 'nested storage'),
        (EMIT, 'this.storage.list(code)', 'code == "l"', 'list storage'),
        (MEASURE, 'this.storage.indirect(code)', 'code == "p"', 'pointer ABI'),
        (MEASURE, 'table.find(name)', '-1', 'reuse'),
        (CLI, 'class Inspection', "import { LlvmFormat } from '../codegen/llvm/llvm-format.nx'; class Inspection", 'reverse dependency'),
        (STORAGE, 'class ValueStorage', "import { LlvmFormat } from '../codegen/llvm/llvm-format.nx'; class ValueStorage", 'reverse dependency'),
    ]:
        assert files[path].count(old) == 1, (path, old)
        try:
            check({**files, path: files[path].replace(old, new)})
        except AssertionError as error:
            assert str(error) == reason, (reason, error)
            print('rejected mutation:', reason)
        else:
            raise AssertionError(('mutation survived', path, old))
