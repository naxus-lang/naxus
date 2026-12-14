"""Compile the same sources in both DI layouts, without a database."""
from pathlib import Path
from shutil import copytree
from subprocess import check_output, run
from tempfile import TemporaryDirectory

compiler = 'target/debug/naxus'


def execute(project, expected):
    for flags in ([], ['--di-stack']):
        ir, exe = root / 'app.ll', root / 'app'
        run([compiler, 'compile', project / 'main.nx', '-o', ir, *flags], check=True)
        run(['llvm-as', ir, '-o', '/dev/null'], check=True)
        run(['xcrun', 'clang', '-fsanitize=address', '-Wno-override-module',
             ir, 'runtime/naxus_rt.c', '-o', exe], check=True)
        output = check_output([exe], text=True)
        assert output == expected, (output, expected)


Path('out').mkdir(exist_ok=True)
with TemporaryDirectory(dir='out') as tmp:
    root = Path(tmp)
    for name in ['cqrs-basic', 'cqrs']:
        project = Path('examples') / name
        execute(project, (project / 'expected.stdout').read_text())
    # Adding a file extends the bus without editing the bus class.
    project = copytree('examples/cqrs', root / 'extended')
    (project / 'queries/count-handler.nx').write_text("""
import { QueryHandler } from 'packages/naxus-cqrs/query-handler';
import { CreateUser } from '../messages/create-user.nx';
@QueryHandler() class CountHandler {
  handle(query: CreateUser): int { return 10; }
}""")
    main = project / 'main.nx'
    original = main.read_text()
    main.write_text(original.replace('return 0.0;', 'console.log(this.queries.execute(create)); return 0.0;'))
    graph = check_output([compiler, 'graph', main], text=True)
    assert 'ctor → CountHandler' in graph and graph.count('GetUserHandler @ offset') == 1, graph
    execute(project, (project / 'expected.stdout').read_text() + '10\n')
    main.write_text(original)
    (project / 'queries/count-handler.nx').write_text("""
import { QueryHandler } from 'packages/naxus-cqrs/query-handler';
import { GetUser } from '../messages/get-user.nx';
@QueryHandler() class CountHandler {
  handle(query: GetUser): int { return 10; }
}""")
    failures = [run([compiler, op, main], capture_output=True, text=True) for op in ['check', 'compile']]
    assert all(r.returncode == 1 for r in failures), failures
    assert failures[0].stderr == failures[1].stderr and "execute(GetUser)" in failures[0].stderr, failures
    print("CQRS: direct, generated, directory extension, duplicate diagnostics passed")
