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
    run(["xcrun", "clang", "-Wno-override-module", "-fsanitize=address", ir,
         "runtime/naxus_rt.c", *([root / "http.c", "runtime/naxus_map.c"] if http else []), "-o", binary], check=True)
    result = run([binary], text=True, capture_output=True)
    assert result.returncode == code, (result.returncode, result.stdout, result.stderr)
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
            put(name.lower()+".nx", f"""import {{ Lifecycle }} from 'stdlib/di/lifecycle';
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
put("http.c", r'''
#include <stdio.h>
#include <string.h>
typedef struct {const char *data; unsigned long len;} Str;
typedef struct {Str *method, *path, *query, *body; void *headers;} Req;
typedef struct {double status; Str *body, *content;} Res;
double naxus_http_serve(double port, void *ctx, const Res *(*cb)(void*,const Req*)) {
    const char *paths[]={"/list","/export","/fail","/missing","/list"};
    for(int i=0; i<5; i++){
        Str get={"GET",3}, path={paths[i],strlen(paths[i])}, empty={"",0};
        Req req={&get,&path,&empty,&empty,NULL};
        printf("%.0f\n",cb(ctx,&req)->status);
    }
    return 0;
}
''')
for name in ("Global", "Audit", "Limit", "Fail"):
    status = "-1.0" if name=="Fail" else "0.0"
    put(name.lower()+".nx", f"""import {{ Interceptor }} from 'stdlib/di/interceptor';
    @Interceptor() class {name} {{
      before() {{console.log("+{name}"); return {status};}}
      after(): void {{console.log("-{name}");}}
      onError(): void {{console.log("!{name}");}}
    }}""")
put("gateway.nx", """import { HttpCompose } from 'stdlib/http/http-compose';
import { Users } from './users.nx';
@HttpCompose() class Gateway { constructor(private u: Users) {} }""")
controller = """import { UseInterceptor } from 'stdlib/di/use-interceptor';
import { Get } from 'stdlib/http/get';
import { HttpResponse } from 'stdlib/http/http-response';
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
app = """import { UseInterceptor } from 'stdlib/di/use-interceptor';
import { Global } from './global.nx';
import { HttpRequest } from 'stdlib/http/http-request';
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
execute(app.replace("Gateway","Users").replace("gateway.nx","users.nx"), expected, http=True)
reject(app.replace("private g: Global, ", ""), "直接注入")
put("users.nx",controller.replace("@UseInterceptor(Limit)", "@UseInterceptor(Audit)"))
reject(app,"重複")
manual = """import { UseInterceptor } from 'stdlib/di/use-interceptor';
import { HttpRequest } from 'stdlib/http/http-request';
import { HttpResponse } from 'stdlib/http/http-response';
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
put("convert.nx", """import { Interceptor } from 'stdlib/di/interceptor';
import { Missing } from './missing.nx';
import { HttpResponse } from 'stdlib/http/http-response';
@Interceptor() class Convert {
  onError(error: Missing): HttpResponse {
    console.log(error.message);
    return new HttpResponse {status: 404.0, body: error.message, contentType: ""};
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
put("exit-status.nx", """import { Interceptor } from 'stdlib/di/interceptor';
import { Missing } from './missing.nx';
@Interceptor() class ExitStatus {
  onError(error: Missing) {console.log(error.message); return 7.0;}
}""")
execute("""import { UseInterceptor } from 'stdlib/di/use-interceptor';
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
put("task.nx", """import { Scoped } from 'stdlib/di/scoped';
import { Request } from './request.nx';
import { Missing } from './missing.nx';
@Scoped(Request) class Task {
  fail(): void {throw new Missing { message: "scoped" };}
}""")
scoped = """import { UseInterceptor } from 'stdlib/di/use-interceptor';
import { AppScope } from 'stdlib/di/app-scope';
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
        .replace("console.log(error.message)", f'console.log("{name}")'))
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
reject(mapped_app, "同じ階層の onError")
print("scope cleanup, reverse error order and mapper priority passed")

# Exercise the public example, including the body of a mapped error.
driver = root / "http.c"
driver.write_text(driver.read_text()
    .replace('"/list","/export","/fail","/missing","/list"',
             '"/users/list","/users/detail","/users/list","/missing","/users/list"')
    .replace('printf("%.0f\\n",cb(ctx,&req)->status);',
             'const Res *r=cb(ctx,&req); printf("%.0f %s\\n",r->status,r->body->data);'))
execute(Path("examples/interceptors/main.nx"), """
request users done success 200 alice
request users 2 failed error 404 user not found
request users done success 200 alice
request success 404 Not Found
request users done success 200 alice""", http=True)
