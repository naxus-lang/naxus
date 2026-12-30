"""Guard every independent integer entry and the checked-value handoff."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2] / "src"
BODY = 'semantic/body/'
REQUIRED = {
    'semantic/types/integer-literal.nx': [
        'if (magnitude > limit)', 'if (digit > last)', 'this.fits(value, kind)'],
    'semantic/types/integer-constraints.nx': [
        'this.numbers.read(text, false)', 'this.numbers.fits(canonical, "int")',
        'this.numbers.read(text, negative)', 'this.numbers.fits(out[item.slot].op, kind)',
        'this.settle(i, "int", out)', 'this.shiftError(out[item.slot].right,'],
    BODY+'evaluation/expression-stack.nx': ['operators.literal(syntax.tokenWord(node.token), site != next, site, out)'],
    BODY+'object-fields.nx': ['initial = ops.atom('],
    BODY+'evaluation/method-state.nx': ['operators.requireType(result, this.resultType,'],
    BODY+'values/local-binding.nx': ['ops.requireType(value, expected,', 'ops.follow(slot, value)'],
    BODY+'calls/method-invocation.nx': ['let expected = members[result - j].typeName', 'ops.requireType(value, expected,'],
    BODY+'calls/builtin-call.nx': ['operators.requireType(a, expected,'],
    BODY+'evaluation/linear-return.nx': ['operators.atom(token.kind,'],
    BODY+'body-operators.nx': ['this.integers.fixed(text)', 'this.integers.unify(a, b, out)'],
    BODY+'scalar-bodies.nx': ['literal.normalize() == text'],
    BODY+'service-template.nx': ['this.replacement = number.normalize()'],
    'semantic/application/service-body.nx': ['number.checked(width, true)', 'literal.checked(width, false)'],
    'semantic/application/application.nx': ['literal.normalize()'],
    'semantic/constants/constant-fields.nx': ['literal.checked(ty, negative)'],
    BODY+'values/constant-access.nx': ['ops.emit(out, ty, raw, -3, -1)'],
    BODY+'body-syntax.nx': ['literal.normalize()', 'bounds.bounded(length)'],
    BODY+'native-bindings.nx': ['literal.normalize()', 'bounds.bounded(digits)'],
    'template/template-expressions.nx': ['scope.parameter(name, args)', 'literal.checked(kind, negative)', 't.integer(i, start, value, kind)'],
    'codegen/llvm/body-emitter.nx': ['values[i].left == -3'],
    'codegen/llvm/method-instructions.nx': ['values[index].left == -3'],
    'codegen/js/js-views.nx': ['this.scalar.immediate(ty, token)'],
    'codegen/js/js-scalar.nx': ['this.immediate(v.typeName, v.op)'],
}
METHOD = BODY+'method-body.nx'
FINISH = 'this.eval.finishIntegers(nodes, syntax, out)'
REPARSE = re.compile(r'\.(?:normalize|fits)\(|(?:numbers|literal|number)\.checked\(|\bliteral\.integer\(|startsWith\("0[xb]"\)|'
                     r'\.op\.(?:length|codePointAt)\(.*?\s[<>]=?\s(?:19|20)\b')


def check(files):
    for path, rules in REQUIRED.items():
        for rule in rules:
            assert rule in files[path], (path, rule)
    assert files[METHOD].count(FINISH) == 2, (METHOD, FINISH)
    for path, text in files.items():
        if path.startswith('codegen/'):
            assert not REPARSE.search(text), (path, 'reparse')
    scalar = files['codegen/js/js-scalar.nx']
    immediate = scalar.split('  immediate(')[1].split('  wrap(')[0]
    assert 'BigInt(' not in immediate and '.asIntN(' not in immediate, ('immediate', 'wrap')


def mutated(path, value, reason):
    try:
        check({**sources, path: value})
    except AssertionError as error:
        assert error.args[0] == reason, error
        print('rejected mutation:', *reason)
        return
    raise AssertionError(('undetected', reason))


if not __debug__:
    raise RuntimeError("Python assertions required")
sources = {f.relative_to(ROOT).as_posix(): re.sub(r'//[^\n]*', '', f.read_text())
           for f in ROOT.rglob('*.nx') if not f.name.endswith('.test.nx')}
check(sources)
# Reproduce entry-specific bypasses without touching the checkout.
bypasses = {
    'this.numbers.read(text, negative)': 'text',
    'this.numbers.read(text, false)': 'text',
    'this.numbers.fits(out[item.slot].op, kind)': 'true',
    'this.numbers.fits(canonical, "int")': 'true',
    'literal.normalize() == text': 'true',
    'literal.normalize()': 'text',
    'number.checked(width, true)': 'g.wordAt(f, item.left)',
    'literal.checked(width, false)': 'text',
    'literal.checked(ty, negative)': 'value',
    'literal.checked(kind, negative)': 't.since(first)',
    'this.replacement = number.normalize()': 'this.replacement = body.substring(this.offset, token.end - item.end)',
    'this.integers.fixed(text)': 'text',
    'operators.literal(syntax.tokenWord(node.token), site != next, site, out)':
        'operators.emit(out, "int", syntax.tokenWord(node.token), -3, -1)',
    'let expected = members[result - j].typeName': 'let expected = "int"',
    'ops.follow(slot, value)': 'ops.pending(value)',
    'values[i].left == -3': 'false',
    'values[index].left == -3': 'false',
    'this.immediate(v.typeName, v.op)': 'v.op',
    'this.scalar.immediate(ty, token)': 'token',
    'scope.parameter(name, args)': '"int"',
}
for path, rules in REQUIRED.items():
    for rule in rules:
        replacement = bypasses.get(rule, 'bypass')
        if rule == 'literal.normalize()' and path == BODY+'body-syntax.nx':
            replacement = 'this.word(nodes, index)'
        if rule == 'literal.normalize()' and path == BODY+'native-bindings.nx':
            replacement = 'this.word(source, tokens, size)'
        mutated(path, sources[path].replace(rule, replacement), (path, rule))
for occurrence in (0, 1):
    pieces = sources[METHOD].split(FINISH)
    calls = [FINISH, FINISH]
    calls[occurrence] = 'true'
    changed = pieces[0] + calls[0] + pieces[1] + calls[1] + pieces[2]
    mutated(METHOD, changed, (METHOD, FINISH))
for path, start, bad in [
        ('codegen/llvm/body-emitter.nx', 'let simple = values[i].left == -3;',
         'if (values[i].op.length() > 19) { name = "0"; }'),
        ('codegen/js/js-emitter.nx', 'let text = a;', 'text = this.literal.integer(text);'),
        ('codegen/js/js-views.nx', 'if (kind == "literal") {',
         'let number = new IntegerLiteral { text: token }; token = number.normalize();')]:
    assert start in sources[path]
    mutated(path, sources[path].replace(start, start + bad), (path, 'reparse'))
js = 'codegen/js/js-scalar.nx'
mutated(js, sources[js].replace('return value + "n";', 'return "BigInt.asIntN(64, BigInt(" + value + "))";'),
        ('immediate', 'wrap'))
