"""AOT integration tests without a database or a listening socket."""
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

compiler = "target/debug/naxus"
work = TemporaryDirectory(dir="out")
root = Path(work.name)
main = root / "main.nx"


def put(name, text):
    (root / name).write_text(text)


def execute(source, expected, code=0, stack=False, http=False):
    if isinstance(source, Path):
        entry = source
    else:
        main.write_text(source)
        entry = main
    ir, binary = root / "app.ll", root / "app"
    cmd = [compiler, "compile", entry, "-o", ir]
    if stack:
        cmd.append("--di-stack")
    run(cmd, check=True)
    run(["llvm-as", ir, "-o", "/dev/null"], check=True)
    ir.write_text(ir.read_text().replace("@malloc(", "@tracked_malloc(").replace("@free(", "@tracked_free("))
    run(["xcrun", "clang", "-Wno-override-module", "-fsanitize=address",
         "-include", "scripts/track-alloc.h", "scripts/track-alloc.c", ir,
         "runtime/naxus_rt.c", *([root / "http.c", root / "paths.c", "runtime/naxus_map.c"] if http else []), "-o", binary], check=True)
    result = run([binary], text=True, capture_output=True)
    assert result.returncode == code, (result.returncode, result.stdout, result.stderr)
    assert "live=0\n" in result.stderr, result
    assert result.stdout.split() == expected.split(), (result.stdout, expected)
    if code == 1:
        assert "naxus:" in result.stderr


def reject(source, expected):
    main.write_text(source)
    results = [run([compiler, op, main], capture_output=True, text=True)
               for op in ("check", "compile")]
    assert all(r.returncode == 1 for r in results), results
    assert results[0].stderr == results[1].stderr
    assert expected in results[0].stderr and results[0].stderr.count("!>") == 1, results


# Static selection uses argument types, not parameter names or the expected return.
put("picker.nx", """object Picker {
  private mark: double;
  pick(v: int) {return v;}
  pick(v: string) {return v;}
}""")
ordinary = """import { Picker } from './picker.nx';
class App {
  run(v: int) {return v;}
  choose() {return this.run(12);}
  choose(v: int) {return "integer";}
  choose(v: string) {return 99;}
  choose(v: int, name: string) {return name;}
  choose(name: string, v: int) {return v;}
  run() {
    let picker = new Picker {mark: 1.0};
    console.log(this.choose());
    console.log(this.choose(picker.pick(1)));
    console.log(this.choose(picker.pick("hello")));
    console.log(this.choose(2, "two"));
    console.log(this.choose("first", 3));
    return 0.0;
  }
}"""
execute(ordinary, "12 integer 99 two 3")
reject(ordinary.replace("choose(v: string)", "choose(other: int)"), "戻り型だけ")
reject(ordinary.replace("this.choose()", "this.choose(true)"), "一致するオーバーロード")
reject(ordinary.replace("this.choose()", "this.choose(1, 2, 3)"), "一致するオーバーロード")

put("first-error.nx", "struct FirstError { code: double; }")
put("second-error.nx", "struct SecondError { code: double; }")
put("third-error.nx", "struct ThirdError { code: double; }")
put("handler.nx", """import { Interceptor } from '@naxus/di/interceptor';
import { FirstError } from './first-error.nx';
import { SecondError } from './second-error.nx';
@Interceptor() class Handler {
  error(e: Error) {console.log("fallback"); return 9.0;}
  error(e: FirstError) {console.log("first"); return e.code;}
  error(): void {console.log("cleanup");}
  error(e: SecondError) {console.log("second"); return e.code;}
}""")
overloaded = """import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Handler } from './handler.nx';
import { FirstError } from './first-error.nx';
import { SecondError } from './second-error.nx';
import { ThirdError } from './third-error.nx';
@UseInterceptor(Handler) class App {
  constructor(private h: Handler) {}
  run(): double {throw new TYPE {code: 7.0};}
}"""
execute(overloaded.replace("TYPE", "FirstError"), "cleanup first", 7)
execute(overloaded.replace("TYPE", "SecondError"), "cleanup second", 7, stack=True)
execute(overloaded.replace("TYPE", "ThirdError"), "cleanup fallback", 9)
print("method and interceptor overloads passed")

put("unit-of-work.nx", '''@decorator()
class UnitOfWork {
  describe() { return new TxRole { owner: "Store", handle: "handle", begin: "open", end: "close" }; }
}''')
cli = """import { Store } from './store.nx';
import { UnitOfWork } from './unit-of-work.nx';
class App {
  constructor(private store: Store) {}
  @UnitOfWork()
  run() { console.log("body"); BODY return 0.0; }
  @UnitOfWork()
  nested() { console.log("nested"); return 0.0; }
}"""
for begin, end, body, expected, code in [
    ("-1.0", "0.0", "", "begin", 1),
    ("0.0", "-1.0", "", "begin body commit", 1),
    ("0.0", "0.0", "", "begin body commit", 0),
    ("0.0", "0.0", 'if (true) {return 0.0;} console.log("late");', "begin body commit", 0),
    ("0.0", "0.0", "this.nested();", "begin body begin rollback", 1),
]:
    put("store.nx", '''class Store {
      private handle: native;
      private active: double;
      open(): double {
        console.log("begin");
        if (this.active == 1.0) { return -2.0; }
        this.active = 1.0;
        return BEGIN;
      }
      close(handle: native, commit: double): double {
        if (commit == 1.0) {console.log("commit");} else {console.log("rollback");}
        return END;
      }
    }'''.replace("BEGIN", begin).replace("END", end))
    execute(cli.replace("BODY", body), expected, code)

for stack in (False, True):
    for fail in (False, True):
        for name, dep in [("First", ""), ("Second", "private f: First")]:
            status = "1.0" if fail and name == "Second" else "0.0"
            put(name.lower()+".nx", f"""import {{ Lifecycle }} from '@naxus/di/lifecycle';
            @Lifecycle() class {name} {{
              constructor({dep}) {{}}
              open() {{console.log("+{name}"); return {status};}}
              close(): void {{console.log("-{name}");}}
            }}""")
        execute("""import { First } from './first.nx';
        import { Second } from './second.nx';
        class App {
          constructor(private s: Second) {}
          run(){console.log("run");return 0.0;}
        }""", "+First +Second -First" if fail else "+First +Second run -Second -First",
                1 if fail else 0, stack)

# Exercise the real generated callback repeatedly in a single bootstrap frame.
put("paths.c", '#define naxus_http_serve unused_serve\n#include "' +
    str(Path("runtime/naxus_http.c").resolve()) + '"\n')
put("http.c", r'''
#include <stdio.h>
#include <string.h>
typedef struct {const char *data; unsigned long len;} Str;
typedef struct {Str *method, *path, *query, *body; void *headers;} Req;
typedef struct {double status; Str *body, *content;} Res;
double naxus_http_serve(double port, void *ctx, const Res *(*cb)(void*,Res*,const Req*)) {
    const char *paths[]={"/list","/export","/fail","/missing","/list"};
    for(int i=0; i<5; i++){
        Str get={"GET",3}, path={paths[i],strlen(paths[i])}, empty={"",0};
        Req req={&get,&path,&empty,&empty,NULL};
        extern void naxus_string_free(Str *);
        Res out={0};
        printf("%.0f\n",cb(ctx,&out,&req)->status);
        naxus_string_free(out.body);
        naxus_string_free(out.content);
    }
    return 0;
}
''')
for name in ("Global", "Audit", "Limit", "Fail"):
    status = "-1.0" if name=="Fail" else "0.0"
    put(name.lower()+".nx", f"""import {{ Interceptor }} from '@naxus/di/interceptor';
    @Interceptor() class {name} {{
      before() {{console.log("+{name}"); return {status};}}
      after(): void {{console.log("-{name}");}}
      error(): void {{console.log("!{name}");}}
    }}""")
put("gateway.nx", """import { HttpCompose } from '@naxus/http/http-compose';
import { Users } from './users.nx';
@HttpCompose() class Gateway { constructor(private u: Users) {} }""")
controller = """import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Get } from '@naxus/http/get';
import { HttpResponse } from '@naxus/http/http-response';
import { Audit } from './audit.nx';
import { Fail } from './fail.nx';
import { Limit } from './limit.nx';
@UseInterceptor(Audit)
class Users {
  constructor(private a: Audit, private l: Limit, private f: Fail) {}
  @Get("/list")
  list() { console.log("body"); return new HttpResponse {status: 200.0, body: "ok", contentType: ""}; }
  @Get("/export") @UseInterceptor(Limit)
  exportRows() { return this.list(); }
  @Get("/fail") @UseInterceptor(Fail)
  fail() { return this.list(); }
}"""
put("users.nx", controller)
app = """import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Global } from './global.nx';
import { HttpRequest } from '@naxus/http/http-request';
import { Gateway } from './gateway.nx';
@UseInterceptor(Global) class App {
  constructor(private g: Global, private http: Gateway) {}
  run() { Http.serve(8080.0, this.http); return 0.0; }
}"""
expected = """
+Global +Audit body -Audit -Global 200
+Global +Audit +Limit body -Limit -Audit -Global 200
+Global +Audit +Fail !Audit !Global 500
+Global -Global 404
+Global +Audit body -Audit -Global 200"""
execute(app, expected, http=True)
# App-level after() fails after the controller has populated the caller's output.
global_file = root / "global.nx"
original = global_file.read_text()
global_file.write_text(original.replace('after(): void {console.log("-Global");}',
                                        'after() {console.log("-Global"); return -1.0;}'))
execute(app, expected.replace("-Global 200", "-Global !Global 500").replace("-Global 404", "-Global !Global 500"), http=True)
global_file.write_text(original)
execute(app.replace("Gateway","Users").replace("gateway.nx","users.nx"), expected, http=True)
reject(app.replace("private g: Global, ", ""), "直接注入")
put("users.nx",controller.replace("@UseInterceptor(Limit)", "@UseInterceptor(Audit)"))
reject(app,"重複")
manual = """import { UseInterceptor } from '@naxus/di/use-interceptor';
import { HttpRequest } from '@naxus/http/http-request';
import { HttpResponse } from '@naxus/http/http-response';
import { Audit } from './audit.nx';
class Users {
  constructor(private a: Audit) {}
  @UseInterceptor(Audit)
  handle(req: HttpRequest) {
    return new HttpResponse {status: 200.0, body: "ok", contentType: ""};
  }
}"""
put("users.nx", manual)
direct = app.replace("Gateway", "Users").replace("gateway.nx", "users.nx")
execute(direct, "+Global +Audit -Audit -Global 200 " * 5, http=True)
reject(direct.replace("Http.serve(8080.0, this.http);", ""), "Http.serve の入口")
print("entry tests passed")

put("missing.nx", "struct Missing { message: string; }")
put("lookup.nx", """import { Missing } from './missing.nx';
class Lookup {
  find(): double {
    let msg = "missing";
    throw new Missing { message: msg };
  }
}""")
put("convert.nx", """import { Interceptor } from '@naxus/di/interceptor';
import { Missing } from './missing.nx';
import { HttpResponse } from '@naxus/http/http-response';
@Interceptor() class Convert {
  error(e: Missing): HttpResponse {
    console.log(e.message);
    return new HttpResponse {status: 404.0, body: e.message, contentType: ""};
  }
}""")
typed = ("import { Convert } from './convert.nx';\nimport { Lookup } from './lookup.nx';\n" +
         controller.replace("private f: Fail", "private f: Fail, private convert: Convert, private lookup: Lookup")
         .replace('@UseInterceptor(Fail)', '@UseInterceptor(Convert)')
         .replace('fail() { return', 'fail() { this.lookup.find(); return'))
put("users.nx", typed)
execute(app, expected.replace("+Fail !Audit !Global 500", "missing !Audit !Global 404"), http=True)
put("users.nx", typed.replace("@UseInterceptor(Convert)", ""))
execute(app, expected.replace("+Fail ", ""), http=True)
put("exit-status.nx", """import { Interceptor } from '@naxus/di/interceptor';
import { Missing } from './missing.nx';
@Interceptor() class ExitStatus {
  error(e: Missing) {console.log(e.message); return 7.0;}
}""")
execute("""import { UseInterceptor } from '@naxus/di/use-interceptor';
import { ExitStatus } from './exit-status.nx';
import { Lookup } from './lookup.nx';
@UseInterceptor(ExitStatus)
class App {
  constructor(private status: ExitStatus, private lookup: Lookup) {}
  run() { this.lookup.find(); console.log("unreachable"); return 0.0; }
}""", "missing", 7)
print("typed errors passed")

# The outer scope and its owned local must survive normal calls and unwind on throw.
put("request.nx", "class Request {}")
put("task.nx", """import { Scoped } from '@naxus/di/scoped';
import { Request } from './request.nx';
import { Missing } from './missing.nx';
@Scoped(Request) class Task {
  fail(): void {throw new Missing { message: "scoped" };}
}""")
scoped = """import { UseInterceptor } from '@naxus/di/use-interceptor';
import { AppScope } from '@naxus/di/app-scope';
import { ExitStatus } from './exit-status.nx';
import { Request } from './request.nx';
import { Task } from './task.nx';
@UseInterceptor(ExitStatus) class App {
  constructor(private status: ExitStatus, private scopes: AppScope) {}
  run() {
    let held = new Missing { message: "owner" };
    this.scopes.withScope<Request>(s => {
      let inner = new Missing { message: "inner" };
      s.resolve<Task>().fail();
      console.log(inner.message);
    });
    console.log(held.message);
    return 0.0;
  }
}"""
execute(scoped, "scoped", 7)
execute(scoped.replace("@UseInterceptor(ExitStatus)", ""), "", 1)
reject(scoped.replace('let held =', 'let held: int ='), "型注釈")

# A typed method mapper takes priority and runs after rollback, before outer cleanup.
put("users.nx", typed.replace("private l: Limit, private f: Fail, private convert: Convert","private convert: Convert, private f: Fail, private l: Limit").replace("@UseInterceptor(Convert)", "@UseInterceptor(Convert) @UseInterceptor(Limit)"))
execute(app, expected.replace("+Fail !Audit !Global 500", "+Limit !Limit missing !Audit !Global 404"), http=True)
# On the same path choose one mapper, from the nearest matching scope.
for name, status in (("Local", 409), ("Outer", 422)):
    put(name.lower() + ".nx", (root / "convert.nx").read_text()
        .replace("class Convert", "class " + name)
        .replace("404.0", str(status) + ".0")
        .replace("console.log(e.message)", f'console.log("{name}")'))
mapped_app = ("import { Outer } from './outer.nx';\n" + app
              .replace("private g:", "private outer: Outer, private g:")
              .replace("@UseInterceptor(Global)", "@UseInterceptor(Outer) @UseInterceptor(Global)"))
mapped_users = ("import { Local } from './local.nx';\n" + typed
                .replace("private a:", "private local: Local, private a:")
                .replace("@UseInterceptor(Audit)", "@UseInterceptor(Local) @UseInterceptor(Audit)"))
for source, failure in [
    (mapped_users, "missing !Audit !Global 404"),
    (mapped_users.replace("@UseInterceptor(Convert)", ""), "!Audit Local !Global 409"),
    (typed.replace("@UseInterceptor(Convert)", ""), "!Audit !Global Outer 422"),
]:
    put("users.nx", source)
    execute(mapped_app, expected.replace("+Fail !Audit !Global 500", failure), http=True)
put("users.nx", mapped_users.replace("@UseInterceptor(Local)", "")
    .replace("@UseInterceptor(Convert)", "@UseInterceptor(Local) @UseInterceptor(Convert)"))
reject(mapped_app, "同じ階層の error")
# A local fallback wins over an outer exact mapper, but loses to any
# exact mapper at the same level, independent of injection order.
local = root / "local.nx"
local.write_text(local.read_text().replace("e: Missing", "e: Error").replace("body: e.message", 'body: "fallback"'))
same_scope = mapped_users.replace("@UseInterceptor(Local)", "").replace(
    "@UseInterceptor(Convert)", "@UseInterceptor(Local) @UseInterceptor(Convert)")
for source, failure in [
    (same_scope, "missing !Audit !Global 404"),
    (same_scope.replace("private local: Local, ", "").replace(
        "private lookup: Lookup", "private lookup: Lookup, private local: Local"), "missing !Audit !Global 404"),
    (mapped_users.replace("@UseInterceptor(Convert)", ""), "!Audit Local !Global 409"),
]:
    put("users.nx", source)
    execute(mapped_app, expected.replace("+Fail !Audit !Global 500", failure), http=True)
print("scope cleanup, reverse error order and mapper priority passed")

# A gateway may override the routing policy without changing any route.
put("users.nx", controller)
put("custom.nx", """import { HttpRequest } from '@naxus/http/http-request';
import { HttpResponse } from '@naxus/http/http-response';
class Custom {
  matches(req: HttpRequest, method: string, path: string, parameter: string): double {
    return 0.0;
  }
  fallback(req: HttpRequest): HttpResponse {
    return new HttpResponse {status: 410.0, body: "gone", contentType: ""};
  }
}""")
gateway = root / "gateway.nx"
gateway.write_text("import { UseRouter } from '@naxus/http/use-router';\n"
                   "import { Custom } from './custom.nx';\n" +
                   gateway.read_text().replace("@HttpCompose()", "@HttpCompose() @UseRouter(Custom)"))
execute(app, "+Global -Global 410 " * 5, http=True)
custom = root / "custom.nx"
custom.write_text(custom.read_text().replace("parameter: string", "parameter: int"))
reject(app, "Custom.matches")

# The .nx router accepts an alias and supplies its own fallback.
execute(Path("examples/routing/main.nx"), "200 200 410 410 200", http=True)

# Exercise the public example, including the body of a mapped error.
driver = root / "http.c"
driver.write_text(driver.read_text()
    .replace('"/list","/export","/fail","/missing","/list"',
             '"/users/list","/users/detail","/users/list","/missing","/users/list"')
    .replace('printf("%.0f\\n",cb(ctx,&out,&req)->status);',
             'const Res *r=cb(ctx,&out,&req); printf("%.0f %s\\n",r->status,r->body->data);'))
execute(Path("examples/interceptors/main.nx"), """
request users done success 200 alice
request users 2 failed error 404 user not found
request users done success 200 alice
request success 404 Not Found
request users done success 200 alice""", http=True)

# Ordinary DI calls recover locally, including handle() on a non-HTTP service.
put("broken.nx", "struct Broken { message: string; }")
put("report.nx", "struct Report { value: string; }")
imports = """import { Interceptor } from '@naxus/di/interceptor';
import { Broken } from './broken.nx';
import { SecondError } from './second-error.nx';
import { Report } from './report.nx';
"""
trace = imports + """@Interceptor() class Trace {
  before(): void { console.log("outer"); }
  after(): void { console.log("done"); }
  error(): void { console.log("cleanup"); }
  error(e: Broken): string { return "outer-exact"; }
}"""
put("trace.nx", trace)
recover = imports + """@Interceptor() class Recover {
  before(): void { console.log("inner"); }
  after(): void { console.log("after"); }
  error(): void { console.log("lost"); }
  error(e: Error): string { return "fallback"; }
  error(e: Broken): string { return e.message; }
}"""
put("recover.nx", recover)
service = """import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Trace } from './trace.nx';
import { Recover } from './recover.nx';
import { Broken } from './broken.nx';
import { Report } from './report.nx';
@UseInterceptor(Trace) class Worker {
  constructor(private trace: Trace, private recover: Recover) {}
  @UseInterceptor(Recover)
  handle(n: int): string {
    if (n == 1) { throw new Broken {message: "recovered"}; }
    return "value";
  }
}"""
put("worker.nx", service)
calls = """import { Worker } from './worker.nx';
class App {
  constructor(private worker: Worker) {}
  run() {
    for (let i = 0; i < 3; i = i + 1) { console.log(this.worker.handle(i)); }
    return 0.0;
  }
}"""
success = "outer inner after done value "
failure = "outer inner lost cleanup "
execute(calls, success + failure + "recovered " + success)
graph = run([compiler, "graph", main], text=True, capture_output=True, check=True).stdout
assert "Worker.handle  Trace → Recover" in graph
assert graph.index("Recover.error(Broken)") < graph.index("Recover.error(Error)") < graph.index("Trace.error(Broken)")
put("recover.nx", recover.replace("error(e: Broken): string { return e.message; }", ""))
execute(calls, success + failure + "fallback " + success, stack=True)
put("recover.nx", recover.replace('console.log("inner");', 'throw new Broken {message: "early"};'))
execute(calls, "outer cleanup outer-exact " * 3)
put("recover.nx", recover.replace('console.log("after");', 'throw new Broken {message: "late"};'))
execute(calls, failure + "late " + failure + "recovered " + failure + "late ")
outer = """import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Handler } from './handler.nx';
""" + calls.replace("class App", "@UseInterceptor(Handler) class App").replace(
    "private worker: Worker", "private worker: Worker, private h: Handler")
for original in ['return e.message;', 'console.log("lost");']:
    put("recover.nx", recover.replace(original, 'throw new SecondError {code: 8.0};'))
    execute(outer, success + "outer inner " + ("lost " if original.startswith("return") else "")
            + "cleanup cleanup second", 8)
put("recover.nx", recover.replace("error(e: Broken): string { return e.message; }",
                                  "error(e: Broken): int { return 1; }"))
reject(calls, "戻り型は string")
put("recover.nx", recover)
put("worker.nx", service.replace("@UseInterceptor(Recover)", "@UseInterceptor(Trace)"))
reject(calls, "重複")
put("pg-settings.nx", 'class PgSettings { conninfo() { return ""; } }')
put("worker.nx", "import { PgSettings } from './pg-settings.nx';\nimport { Transactional } from '@naxus/db/transactional';\n" +
    service.replace("@UseInterceptor(Recover)", "@Transactional()"))
reject(calls, "HTTP の入口")
put("worker.nx", service.replace("@UseInterceptor(Trace)", "").replace("): string", "): Report")
    .replace('return "value";', 'return new Report {value: "value"};'))
put("recover.nx", imports + """@Interceptor() class Recover {
  after(): void {throw new Broken {message: "after"};}
  error(e: Broken): Report {return new Report {value: e.message};}
}""")
execute(calls.replace("console.log(this.worker.handle(i));", "let r = this.worker.handle(i); console.log(r.value);"),
        "after recovered after")
put("worker.nx", service.replace("@UseInterceptor(Trace)", "").replace("): string", "): void")
    .replace('return "value";', 'console.log("ok");'))
put("recover.nx", imports + """@Interceptor() class Recover {
  error(e: Broken): void {console.log(e.message);}
}""")
execute(calls.replace("console.log(this.worker.handle(i));", "this.worker.handle(i);"), "ok recovered ok")
put("recover.nx", imports + """@Interceptor() class Recover {
  before(): void {console.log("call");}
}""")
put("worker.nx", service.split("  handle(")[0].replace("@UseInterceptor(Trace)", "") +
    "  identity<T>(v: T): T {return v;} }")
execute(calls.replace("this.worker.handle(i)", "this.worker.identity(i)"), "call 0 call 1 call 2")
# A concrete specialization must still agree with the mapper's return type.
put("recover.nx", recover)
reject(calls.replace("this.worker.handle(i)", "this.worker.identity(i)"), "戻り型は int")
# A decorator on one overload must not intercept its sibling.
put("worker.nx", service.replace("@UseInterceptor(Trace)", "").replace(
    "@UseInterceptor(Recover)", 'handle(s: string): string {return s;} @UseInterceptor(Recover)'))
execute(calls.replace("for (let i", 'console.log(this.worker.handle("plain")); for (let i'),
        "plain inner after value inner lost recovered inner after value")
print("method recovery, cleanup, propagation, return types and generic calls passed")
