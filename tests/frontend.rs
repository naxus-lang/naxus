use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Output},
};

struct Project(PathBuf);
impl Project {
    fn new(test: &str) -> Self {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("out")
            .join(format!("frontend-{}-{test}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        Self(dir)
    }
    fn write(&self, file: &str, source: &str) {
        fs::write(self.0.join(file), source).unwrap();
    }
    fn run(&self, command: &str) -> Output {
        Command::new(env!("CARGO_BIN_EXE_naxus"))
            .args([command, "main.nx"])
            .current_dir(&self.0)
            .output()
            .unwrap()
    }
    fn reject(&self, needle: &str) {
        let check = self.run("check");
        let compile = self.run("compile");
        let text = String::from_utf8_lossy(&check.stderr);
        assert_eq!(check.status.code(), Some(1), "{text}");
        assert_eq!(check.status, compile.status);
        assert_eq!(check.stderr, compile.stderr);
        assert_eq!(text.matches("!>").count(), 1, "{text}");
        assert!(text.contains(needle), "{text}");
    }
}
impl Drop for Project {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn check_does_not_emit_and_preserves_imported_positions() {
    let p = Project::new("check");
    p.write("main.nx","import { Foo } from './foo.nx'; class App {constructor(private foo: Foo){} run(){ return 0.0; } }");
    p.write("foo.nx", "class Foo {}");
    assert!(p.run("check").status.success());
    assert!(!p.0.join("out").exists());
    let prefix = r#"  show(): void {console.log("日本語😀"); "#;
    p.write(
        "foo.nx",
        &format!("class Foo {{\n{prefix}let x: int = true; }}\n}}"),
    );
    p.reject(&format!("foo.nx:2:{} !>", prefix.chars().count() + 1));
    assert!(p.run("graph").status.success());
    p.write("foo.nx", "class Foo {\n  @Missing()\n  test(): void {}\n}");
    p.reject("foo.nx:2:3 !>");
    p.write(
        "foo.nx",
        "class Foo {\n  constructor(private dep: Missing) {}\n}",
    );
    p.reject("foo.nx:2:23 !>");
    p.write("foo.nx","class Foo {\n  test(): void {let a = new Map<string, string> {}; let b = a; a.get(\"k\");}\n}");
    p.reject("foo.nx:2:");
    assert!(!p.0.join("out").exists());
}

#[test]
fn qualified_constants_require_a_local_import_and_aliases_are_lexical() {
    let p = Project::new("const");
    let schema = include_str!("../examples/pg/schema/tables.nx");
    p.write("tables.nx", schema);
    p.write(
        "other.nx",
        &schema
            .replace("Tables", "Other")
            .replace("\"users\"", "\"others\""),
    );
    p.write(
        "bridge.nx",
        "import { Tables } from './tables.nx'; class Bridge {}",
    );
    p.write(
        "pg-settings.nx",
        include_str!("../examples/pg/pg-settings.nx"),
    );
    let write = |imports: &str, body: &str| {
        p.write(
            "main.nx",
            &format!(
                r#"
        import {{ Pg }} from '@naxus/db/pg.nx';
        import {{ PgSettings }} from './pg-settings.nx';
        import {{ Other }} from './other.nx';
        import {{ Bridge }} from './bridge.nx';
        {imports}
        class App {{constructor(private pg: Pg) {{}} run() {{ {body} return 0.0; }} }}
        "#
            ),
        );
    };
    let import = "import { Tables } from './tables.nx';";
    let query = "this.pg.from(Tables.users).select(Tables.users.id).many();";
    write(
        import,
        &format!(
            "{query} let users = Tables.users; this.pg.from(users).select(users.id).many(); this.pg.from(Other.users).select(Other.users.id).many();"
        ),
    );
    let result = p.run("compile");
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    let ir = fs::read_to_string(p.0.join("out/main.ll")).unwrap();
    assert_eq!(ir.matches("call ptr @Pg_queryRows.generic.").count(), 3);
    assert!(ir.contains(r#"SELECT \22id\22 FROM \22users\22"#));
    assert!(ir.contains(r#"SELECT \22id\22 FROM \22others\22"#));
    assert!(!ir.contains("%Tables"));
    write("", query);
    p.reject("テーブルハンドル");
    write(
        import,
        "{let users = Tables.users;} this.pg.from(users).select(users.id).many();",
    );
    p.reject("users");
    write(import, "let users = Tables.users; users = Tables.users;");
    p.reject("再代入");
    p.write("tables.nx", "let users = 0;");
    p.reject("namespace");
    p.write(
        "tables.nx",
        "namespace Tables {const users = 0; const users = 1;}",
    );
    p.reject("重複");
}

#[test]
fn overload_resolution_uses_argument_types_and_preserves_source_locations() {
    let p = Project::new("overloads");
    let app = r#"import { Lookup } from './lookup.nx';
class App {
  constructor(private lookup: Lookup) {}
  run() {
    let id: int = this.lookup.find("alice");
    let label: string = this.lookup.find(id);
    return this.lookup.find(id, label);
  }
}"#;
    let lookup = r#"class Lookup {
  find(id: int) { return "alice"; }
  find(label: string) { return 1; }
  find(id: int, label: string) { return 0.0; }
}"#;
    p.write("main.nx", app);
    p.write("lookup.nx", lookup);
    let output = p.run("compile");
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let ir = fs::read_to_string(p.0.join("out/main.ll")).unwrap();
    for ty in ["i64", "ptr", "double"] {
        assert_eq!(ir.matches(&format!("call {ty} @Lookup_find.")).count(), 1);
    }
    p.write(
        "main.nx",
        &app.replace("find(id, label)", "find(label, id)"),
    );
    p.reject("一致するオーバーロード");
    p.write("main.nx", app);
    p.write(
        "lookup.nx",
        &lookup.replace("find(label: string)", "find(other: int)"),
    );
    p.reject("lookup.nx:3:");
}

#[test]
fn overloaded_error_handlers_require_distinct_borrowed_structs_or_error() {
    let p = Project::new("handlers");
    p.write(
        "main.nx",
        r#"import { UseInterceptor } from '@naxus/di/use-interceptor';
import { Handler } from './handler.nx';
@UseInterceptor(Handler) class App {
  constructor(private handler: Handler) {}
  run() {return 0.0;}
}"#,
    );
    let handler = r#"import { Interceptor } from '@naxus/di/interceptor';
@Interceptor() class Handler {
  error(): void {}
  error(e: Error) {return 7.0;}
}"#;
    p.write("handler.nx", handler);
    assert!(p.run("check").status.success());
    p.write("handler.nx", &handler.replace("e: Error", "e: int"));
    p.reject("struct または Error");
    p.write("handler.nx", &handler.replace("return 7.0;", "return e;"));
    p.reject("Error は返せません");
}

#[test]
fn nullable_assignment_diagnostics() {
    let p = Project::new("nullable-assignment");
    p.write(
        "row.nx",
        include_str!("fixtures/nullable-assignment/row.nx"),
    );
    p.write(
        "main.nx",
        include_str!("fixtures/nullable-assignment/main.nx"),
    );
    p.reject("nullable 変数への再代入には未対応です");
}
