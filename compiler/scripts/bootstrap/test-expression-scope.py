"""Expression-owned native DI children. Check source, actual calls and lifetime."""
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


FIXTURE = Path(__file__).parent / "fixtures/expression-scope"


def run(*args, status=0):
    p = subprocess.run(args, capture_output=True, text=True, timeout=45)
    assert p.returncode == status, (args, p.returncode, p.stdout[:900], p.stderr[:900])
    return p.stdout + p.stderr


def check_detach(ir, groups):
    # Identify the caller's scope storage at each actual producer call.
    # Counts for the enclosing withScope blocks are deliberately irrelevant.
    body = ir.split("define internal ptr @Reader.read$(", 1)[1].split("} define", 1)[0]
    normal, failure = body.split("propagate:", 1)
    calls = re.findall(r"call ptr @Pg\.from\$[^(]*\([^)]*ptr (%\w+), ptr %failed\)", normal)
    assert len(calls) == sum(groups) and len(set(calls)) == len(calls), calls
    order = []
    offset = 0
    for count in groups:
        order.extend(reversed(calls[offset:offset + count]))
        offset += count
    detach = r"call void @nx_unbind_owner\(ptr (%\w+)\)"
    assert re.findall(detach, normal) == order
    assert re.findall(detach, failure) == calls[::-1]


def verify(sdk, work):
    driver = sdk / "bin/naxus-compiler"
    pkg = sdk / "packages"
    root = work / "example"
    shutil.copytree(FIXTURE, root)
    app = root / "main.nx"
    pg = root / "pg.nx"
    reader = root / "reader.nx"
    query = root / "pg-query.nx"

    def execute(name, expected):
        run(driver, "check", app, pkg)
        for profile in ("debug", "release"):
            dest = work / f"{name}-{profile}"
            flags = ["--release"] if profile == "release" else []
            run(driver, "build", app, sdk, dest, *flags)
            ir = (dest / "main.ll").read_text()
            assert all(x not in ir for x in ("@nx_app_select", "@nxpq_", "@PQexec"))
            result = run(dest / "naxus").splitlines()
            assert result == expected, (profile, result, expected)
        print(name, "debug/release OK")
        return ir

    def reject(file, before, after, message):
        original = file.read_text()
        assert before in original
        file.write_text(original.replace(before, after))
        try:
            ir = work / "invalid.ll"
            p = run(driver, "compile", app, pkg, ir, status=1)
            assert message in p and not ir.exists(), (message, p)
        finally:
            file.write_text(original)

    # A query observes the send in many(), never the sends in the following
    # statements. Re-entering the outer transaction resumes the first session.
    expected = "31 31 1 Ada 31 31 1 Ada 2 31 31 3 Ada 2 Ada 4".split()
    # The same imported scopes must be available in App helper methods.
    entry = app.read_text()
    app.write_text(entry.replace("  run() {", "  run() { this.work(); return 0.0; }\n  work(): void {")
                   .replace("    return 0.0;\n", ""))
    execute("helper", expected)
    # Only the boundary service imports Reader. App does not import any of
    # its scoped dependencies, and resolving them must not widen their scope.
    boundary = root / "boundary.nx"
    boundary.write_text(entry.replace("class App", "class Boundary")
                        .replace("  run() {", "  work(): void {").replace("    return 0.0;\n", ""))
    app.write_text("""import { Boundary } from './boundary.nx';
class App {
  constructor(private boundary: Boundary) {}
  run() { this.boundary.work(); return 0.0; }
}
""")
    ir = execute("boundary", expected)
    check_detach(ir, [1, 1])
    reject(boundary, "withScope<Transaction>(outer", "withScope<Events>(outer", "different scope")
    reject(boundary, "resolve<Reader>", "resolve<Events>", "unknown scoped service")
    app.write_text(entry)
    ir = execute("transaction", expected)
    for call in ("@Pg.from$", "@PgQuery.select$", "@PgQuery.many$", "@nx_unbind_owner"):
        assert call in ir, call
    check_detach(ir, [1, 1])
    reject(reader, "List<UserRow> = this.pg", "List<int> = this.pg", "initializer type mismatch")
    reject(query, "many()", "absent()", "unresolved method PgQuery.many")
    reject(reader, "users.id, users.name", "users.name, users.id", "mapped field type mismatch")
    reject(reader, "users.id, users.name", "users.id, users.missing", "unknown mapped field")
    reject(reader, "let rows =", "let escaped = this.pg.from(users); let rows =", "expression-scoped")
    reject(pg, "Factory<PgQuery>", "Factory<UserRow>", "Factory")
    reject(pg, "query.create()", "query.create(1)", "expected return")
    reject(pg, "return this.query.create().from(table.sqlIdentifier);",
           "let q = this.query.create(); return q;", "expected return")
    reject(pg, "private query: Factory<PgQuery>", "private q: PgQuery, private query: Factory<PgQuery>", "requires Factory")
    reject(root / "pg-session.nx", "@Scoped(Transaction)",
           "import { Events } from './events.nx';\n@Scoped(Events)", "DI")
    reject(pg, "Factory<PgQuery>", "Factory", "Factory")
    reject(pg, "Factory<PgQuery>", "Factory<PgQuery, PgQuery>", "Factory")
    reject(pg, "Factory<PgQuery>", "Factory<PgQuery?>", "Factory")
    original = reader.read_text()
    definition = query.read_text()
    # The two signatures have the same arity. The descriptor's declared
    # value type must select the method independently of declaration order.
    swapped = """  select(name: Column<string, string>, id: Column<string, int>): PgQuery {
    this.state = this.state + name._brand * 10 + id._brand;
    return this;
  }

"""
    mixed = original.replace("users.id, users.name", "Tables.users.name, users.id", 1)
    for order, marker in (("first", "  select("), ("last", "  many(")):
        assert marker in definition
        label = "select(" if order == "first" else "project("
        reader.write_text(mixed.replace("select(", label))
        query.write_text(definition.replace(marker, swapped + marker).replace("select(", label))
        ir = execute("overload-" + order, "40 31 1 Ada 40 31 1 Ada 2 40 31 3 Ada 2 Ada 4".split())
        check_detach(ir, [1, 1])
        reject(reader, "Tables.users.name, users.id", "users.id, users.id", "mapped field type mismatch")
    reader.write_text(original)
    query.write_text(definition)
    reader.write_text(original.replace(".many()", ".loadRows()"))
    query.write_text(definition.replace("many()", "loadRows()").replace('"Ada"', '"Grace"'))
    ir = execute("renamed", ["Grace" if x == "Ada" else x for x in expected])
    assert "loadRows" in ir
    reader.write_text(original)
    query.write_text(definition)

    # Two live receivers in a single statement. Both must still be listening
    # during combine, and neither may remain subscribed after it returns.
    reader.write_text(original.replace("  read():", """  combine(a: List<UserRow>, b: List<UserRow>): void {
    this.events.send(40);
    console.log(a[0].id);
    console.log(b[0].id);
  }

  read():""").replace("    let rows =", """    this.combine(this.pg.from(users).select(users.id, users.name).many(),
                 this.pg.from(users).select(users.id, users.name).many());
    this.events.send(99);
    let rows ="""))
    ir = execute("nested", ("31 31 31 51 51 1 2 31 31 3 Ada " * 2 +
                       "4 31 31 31 51 51 5 6 31 31 7 Ada 4 Ada 8").split())

    check_detach(ir, [2, 1, 1])
    reader.write_text(original)
    # A child may own ordinary objects. Their storage must be fresh each
    # time through the same loop site, and its release must follow detach.
    (root / "accumulator.nx").write_text("""object Accumulator {
  private value: int;
  bump(): int { this.value = this.value + 1; return this.value; }
}
""")
    (root / "counter.nx").write_text("""import { Events } from './events.nx';
import { Accumulator } from './accumulator.nx';
class Counter {
  private count: Accumulator = new Accumulator { value: 0 };
  constructor(private events: Events) {}
  start(): Counter {
    this.events.updated().subscribe(this, x => this.seen(x));
    return this;
  }
  seen(x: int): void { console.log(x); }
  read(): int { this.events.send(7); return this.count.bump(); }
}
""")
    app.write_text("""import { Factory } from '@naxus/di/factory';
import { Counter } from './counter.nx';
import { Events } from './events.nx';
class App {
  constructor(private factory: Factory<Counter>, private events: Events) {}
  read(): int { return this.factory.create().start().read(); }
  run() {
    for (let i = 0; i < 4; i = i + 1) {
      console.log(this.read());
      this.events.send(8);
      if (this.factory.create().start().read() == 1) { this.events.send(9); }
    }
    return 0.0;
  }
}
""")
    execute("loop", ["7", "1", "7"] * 4)
    reject(app, "return this.factory.create().start().read();",
           "let x = this.factory.create(); return x.read();", "expression-scoped")
    (root / "factory.nx").write_text("class Factory<T> {}")
    reject(app, "@naxus/di/factory", "./factory.nx", "unresolved method Factory.create")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        verify(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
