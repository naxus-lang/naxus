//! 所有権・DI ルールの静的チェック回帰（ミニ KV / Map / struct 題材）。

mod support;

use support::{TempNx, assert_check_err, assert_check_ok};

#[test]
fn check_kv_probe_ok() {
    let fx = TempNx::new("kv-ownership-ok");
    fx.write(
        "kv-service.nx",
        r#"
class KvService {
  probe() {
    Kv.set("a", "1");
    Kv.set("a", "2");
    let s = Kv.get("a");
    Kv.del("a");
    return s;
  }
}
"#,
    );
    fx.write(
        "main.nx",
        r#"
import { KvService } from './kv-service.nx';
class App {
  constructor(private kv: KvService) {}
  run() {
    return this.kv.probe();
  }
}
"#,
    );
    assert_check_ok(&fx.main_path());
}

#[test]
fn check_return_instance_field_rejected() {
    let fx = TempNx::new("return-this-field");
    fx.write("kv-service.nx", "class KvService { tag() { return 0; } }\n");
    fx.write(
        "main.nx",
        r#"
import { KvService } from './kv-service.nx';
class App {
  constructor(private kv: KvService) {}
  run() {
    return this.kv;
  }
}
"#,
    );
    assert_check_err(
        &fx.main_path(),
        &["インスタンスフィールド", "this.kv", "return"],
    );
}

#[test]
fn check_return_param_struct_rejected() {
    let fx = TempNx::new("return-param-struct");
    fx.write(
        "point.nx",
        r#"
struct Point {
  x: double;
  y: double;
}
"#,
    );
    fx.write(
        "geo.nx",
        r#"
import { Point } from './point.nx';
class Geo {
  steal(p: Point) {
    return p;
  }
}
"#,
    );
    fx.write(
        "main.nx",
        r#"
import { Geo } from './geo.nx';
class App {
  constructor(private geo: Geo) {}
  run() { return 0; }
}
"#,
    );
    assert_check_err(&fx.main_path(), &["引数 `p`", "return"]);
}

#[test]
fn check_use_after_move_non_copy_local() {
    let fx = TempNx::new("use-after-move");
    fx.write(
        "svc.nx",
        r#"
class Svc {
  bad() {
    let m = new Map<string, string> { };
    return m;
    m.set("a", "1");
    return 0.0;
  }
}
"#,
    );
    fx.write(
        "main.nx",
        r#"
import { Svc } from './svc.nx';
class App { constructor(private s: Svc) {} run() { return 0; } }
"#,
    );
    assert_check_err(&fx.main_path(), &["移動済み", "`m`"]);
}

#[test]
fn check_param_struct_pass_then_use_ok() {
    let fx = TempNx::new("param-struct-still-usable");
    fx.write(
        "point.nx",
        r#"
struct Point {
  x: double;
  y: double;
}
"#,
    );
    fx.write(
        "geo.nx",
        r#"
import { Point } from './point.nx';
class Geo {
  lengthSq(p: Point) {
    return p.x * p.x + p.y * p.y;
  }
}
"#,
    );
    fx.write(
        "main.nx",
        r#"
import { Point } from './point.nx';
import { Geo } from './geo.nx';
class App {
  constructor(private geo: Geo) {}
  run() {
    let p = new Point { x: 3.0, y: 4.0 };
    let a = this.geo.lengthSq(p);
    let b = this.geo.lengthSq(p);
    return a + b;
  }
}
"#,
    );
    assert_check_ok(&fx.main_path());
}

fn ownership_case(body: &str) -> TempNx {
    let fx = TempNx::new("ownership");
    fx.write("user.nx", "struct User { id: double; }");
    fx.write(
        "team.nx",
        "import { User } from './user.nx'; struct Team { lead: User; users: List<User>; }",
    );
    fx.write(
        "http-response.nx",
        "struct HttpResponse { status: double; }",
    );
    fx.write(
        "main.nx",
        &format!(
            "import {{ Team }} from './team.nx';
             import {{ User }} from './user.nx';
             import {{ HttpResponse }} from './http-response.nx';
             class App {{
               read(u: User) {{ return u.id; }}
               probe(p: User) {{ {body} }}
               run() {{ return 0.0; }}
             }}"
        ),
    );
    fx
}

#[test]
fn let_moves_an_owned_struct_but_reads_and_primitive_assignments_copy() {
    let fx = ownership_case(
        "let a = new User { id: 1.0 };
         let n = this.read(a);
         let b: User = a;
         let c = b;
         let x = n;
         x = x + n;
         return c.id + x;",
    );
    assert_check_ok(&fx.main_path());
    for usage in [
        "let x = a;",
        "let x = new User { id: this.read(a) };",
        "console.log(true ? b.id : a.id);",
        "if (a.id > 0.0) { return b.id; }",
        "for (; a.id > 0.0; ) {}",
        "for (let i = 0.0; i < 1.0; i = i + a.id) {}",
        "return a.id + b.id;",
    ] {
        let fx = ownership_case(&format!(
            "let a = new User {{ id: 1.0 }}; let b = a; {usage} return b.id;"
        ));
        assert_check_err(&fx.main_path(), &["移動済み", "`a`"]);
    }
}

#[test]
fn map_receiver_is_checked_after_move() {
    let fx = ownership_case(
        r#"let a = new Map<string, string> {};
           let b = a;
           b.set("k", "v");
           return b.get("k");"#,
    );
    assert_check_ok(&fx.main_path());
    let fx = ownership_case(r#"let a = Http.parseQuery("k=v"); let b = a; return a.get("k");"#);
    assert_check_err(&fx.main_path(), &["移動済み", "`a`"]);
}

#[test]
fn projected_list_moves_without_owning_its_indexed_rows() {
    use naxus_syntax::{ast::TopLevel, check, load_program, parse_source_file, resolve};
    let main =
        std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../examples/pg/main.nx");
    let mut program = load_program(&main).unwrap();
    for (usage, expected) in [
        ("console.log(row.id);", None),
        ("console.log(a[0].id);", Some("移動済み")),
        ("let copy = row; console.log(row.id);", Some("移動済み")),
        ("let next = b; console.log(row.id);", None),
    ] {
        let source = format!(
            "class PgService {{
               constructor(private pg: Pg) {{}}
               probe() {{
                 let users = Tables.users;
                 let a = this.pg.from(users).select(users.id, users.name).many();
                 let b: List<UserRow> = a;
                 let row = b[0];
                 {usage}
                 return 0.0;
               }}
             }}"
        );
        let naxus_syntax::ast::FileDecl::Class(service) = parse_source_file(&source).unwrap().decl
        else {
            unreachable!()
        };
        let item = program
            .items
            .iter_mut()
            .find(|i| matches!(i, TopLevel::Class(c) if c.name == "PgService"))
            .unwrap();
        let mut service = service;
        naxus_syntax::load::bind_constants(&mut service, &program.imported_module_bindings)
            .unwrap();
        *item = TopLevel::Class(service);
        let result = check(&mut resolve(&program).unwrap());
        match expected {
            Some(message) => {
                support::assert_err_contains(&result.unwrap_err().to_string(), &[message])
            }
            None => result.unwrap(),
        }
    }
}

#[test]
fn branch_join_uses_only_paths_that_continue() {
    for body in [
        "if (p.id) { let b = a; return b.id; } return a.id;",
        "if (p.id) { let b = a; return b.id; } else { let b = a; return b.id; }",
        "if (p.id) { { let b = a; return b.id; } } else { console.log(a.id); } return a.id;",
    ] {
        let fx = ownership_case(&format!("let a = new User {{ id: 1.0 }}; {body}"));
        assert_check_ok(&fx.main_path());
    }
    for body in [
        "if (p.id) { let b = a; }",
        "if (p.id) { console.log(a.id); } else { let b = a; }",
        "{ let b = a; }",
    ] {
        let fx = ownership_case(&format!(
            "let a = new User {{ id: 1.0 }}; {body} return a.id;"
        ));
        assert_check_err(&fx.main_path(), &["移動済み", "`a`"]);
    }
    let fx = ownership_case(
        "let response = new HttpResponse { status: 200.0 };
         if (p.id) { return response; }
         return response;",
    );
    assert_check_ok(&fx.main_path());
}

#[test]
fn only_loop_carried_moves_are_rejected() {
    for body in [
        "let a = new User { id: 1.0 }; for (; p.id; ) { let b = a; }",
        "for (let a = new User { id: 1.0 }; p.id; ) { if (p.id) { let b = a; } }",
    ] {
        let fx = ownership_case(&format!("{body} return 0.0;"));
        assert_check_err(&fx.main_path(), &["ループ", "`a`"]);
    }
    let fx = ownership_case(
        "let a = new User { id: 1.0 };
         for (let i = 0; i < 3; i = i + 1) {
           let b = new User { id: p.id };
           let c = b;
           if (c.id) { let d = a; return d.id; }
         }
         return a.id;",
    );
    assert_check_ok(&fx.main_path());
}

#[test]
fn declarations_do_not_leak_between_lexical_scopes() {
    for body in [
        "{ let x = 1.0; } return x;",
        "if (true) { let x = 1.0; } else { return x; } return 0.0;",
        "for (let x = 0.0; x < 1.0; x = x + 1.0) {} return x;",
        "for (; false; console.log(x)) { let x = 1.0; } return 0.0;",
        "for (; false; ) { let x = 1.0; } return x;",
    ] {
        assert_check_err(&ownership_case(body).main_path(), &["未定義の変数", "x"]);
    }
    let fx = ownership_case(
        "{ let x = new User { id: 1.0 }; let y = x; }
         let x = new User { id: 2.0 }; return x.id;",
    );
    assert_check_ok(&fx.main_path());
}

#[test]
fn synchronous_scope_moves_captured_owners() {
    let fx = TempNx::new("ownership-with-scope");
    fx.write("app-scope.nx", "class AppScope {}");
    fx.write("world.nx", "class World {}");
    fx.write(
        "main.nx",
        r#"import { AppScope } from './app-scope.nx';
           import { World } from './world.nx';
           class App {
             constructor(private factory: AppScope) {}
             run() {
               let a = new Map<string, string> {};
               this.factory.withScope<World>(s => { let b = a; });
               return a.get("k");
             }
           }"#,
    );
    assert_check_err(&fx.main_path(), &["移動済み", "`a`"]);
}

#[test]
fn borrows_are_lexical_and_cannot_become_owners() {
    let fx = ownership_case(
        r#"let team = Json.decode<Team>("");
           { let lead = team.lead; let first = team.users[0]; console.log(this.read(lead), first.id); }
           let next = team;
           return next.lead.id;"#,
    );
    assert_check_ok(&fx.main_path());
    for (usage, reason) in [
        ("let x = p; return x.id;", "引数 `p`"),
        ("let x = team.lead; return x;", "借用"),
        ("let x = team.users; return x.length();", "借用"),
        (
            "let x = new Team { lead: p, users: team.users }; return x.lead.id;",
            "借用",
        ),
        ("let x = team.users[0]; let y = x; return x.id;", "移動済み"),
        (
            "let x = team.lead; { let y = team; } return x.id;",
            "借用中",
        ),
        (
            "let x = team.lead; let y = team.users[0]; let z = team; return x.id;",
            "借用中",
        ),
        (
            "let x = new User { id: 1.0 }; { x = team.lead; } return x.id;",
            "再代入",
        ),
        (
            "let x = new User { id: 1.0 }; return this.read(x = p);",
            "再代入",
        ),
        ("let x: User; return x.id;", "初期化式"),
        ("let x = true ? p : team.lead; return x.id;", "所有権"),
    ] {
        let fx = ownership_case(&format!(r#"let team = Json.decode<Team>(""); {usage}"#));
        assert_check_err(&fx.main_path(), &[reason]);
    }
}
