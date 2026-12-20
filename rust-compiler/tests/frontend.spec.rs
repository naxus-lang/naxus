use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Output},
};

struct Project(PathBuf);
impl Project {
    fn new(test: &str) -> Self {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../out")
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
    assert!(!p.0.join("../out").exists());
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
    assert!(!p.0.join("../out").exists());
}

#[test]
fn qualified_constants_require_a_local_import_and_aliases_are_lexical() {
    let p = Project::new("const");
    let schema = include_str!("../../examples/pg/schema/tables.nx");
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
        include_str!("../../examples/pg/pg-settings.nx"),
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

#[test]
fn syntax_errors_in_imports_keep_the_scalar_column_in_every_loader() {
    let p = Project::new("parse-column");
    p.write("main.nx", "import { Valid } from './valid.nx';\nimport { Broken } from './broken.nx';\nclass App { run(){ return 0.0; } }");
    p.write("valid.nx", "class Valid {}");
    p.write(
        "broken.nx",
        "class Broken {\n  run() { let label = \"𠮷\"; let x = ; return 0.0; }\n}\n",
    );
    p.reject("broken.nx:2:36 !> 式を書いてください");
    let expected = p.run("check");
    for flags in [&["--parse-jobs", "2"][..], &["--incremental"]] {
        let output = Command::new(env!("CARGO_BIN_EXE_naxus"))
            .args(["compile", "main.nx"])
            .args(flags)
            .current_dir(&p.0)
            .output()
            .unwrap();
        assert_eq!(output.status, expected.status);
        assert_eq!(output.stderr, expected.stderr);
    }
}

#[test]
fn first_scope_diagnostic_is_stable_across_processes() {
    let p = Project::new("scope-order");
    p.write("http-request-scope.nx", "class HttpRequestScope {}");
    p.write(
        "request-cache.nx",
        include_str!("../../examples/di-scopes/request-cache.nx"),
    );
    for (file, name) in [
        ("audit-service.nx", "AuditService"),
        ("other-service.nx", "OtherService"),
    ] {
        p.write(file, &format!("import {{ RequestCache }} from './request-cache.nx';\nclass {name} {{ constructor(private cache: RequestCache) {{}} }}"));
    }
    p.write("main.nx", "import { OtherService } from './other-service.nx';\nimport { AuditService } from './audit-service.nx';\nclass App { constructor(private a: AuditService, private b: OtherService) {} run(){return 0.0;} }");
    for _ in 0..8 {
        p.reject("DI スコープ違反: AuditService");
    }
}

fn split(p: &Project, input: &str, count: &str) -> Output {
    Command::new(env!("CARGO_BIN_EXE_naxus"))
        .args(["compile", input, "--emit-units", count, "-o", "units"])
        .current_dir(&p.0)
        .output()
        .unwrap()
}

const APP: &str = "class App { run() { return 1.0; } }";

#[test]
fn split_removes_only_owned_units_after_success() {
    let p = Project::new("shrink");
    p.write("main.nx", APP);
    let initial = split(&p, "main.nx", "4");
    assert!(initial.status.success(), "{:?}", initial.stderr);
    let dir = p.0.join("units");
    p.write("units/unit42.ll", "unrelated");
    let saved = fs::read(dir.join("unit3.ll")).unwrap();
    p.write("main.nx", "class App {");
    assert!(!split(&p, "main.nx", "2").status.success());
    assert_eq!(saved, fs::read(dir.join("unit3.ll")).unwrap());
    p.write("main.nx", APP);
    assert!(split(&p, "main.nx", "2").status.success());
    for i in 0..4 {
        assert_eq!(dir.join(format!("unit{i}.ll")).exists(), i < 2);
    }
    assert_eq!(
        fs::read_to_string(dir.join("unit42.ll")).unwrap(),
        "unrelated"
    );
}

#[test]
fn split_rejects_conflicts_before_replacing_any_file() {
    let p = Project::new("conflict");
    p.write("main.nx", APP);
    p.write("other.nx", APP);
    assert!(split(&p, "main.nx", "4").status.success());
    let dir = p.0.join("units");
    let before = fs::read(dir.join("unit0.ll")).unwrap();
    let inventory = fs::read(dir.join(".naxus-units")).unwrap();
    assert!(!split(&p, "other.nx", "2").status.success());
    p.write("main.nx", &APP.replace("1.0", "42.0"));
    p.write("units/unit3.ll", "mine");
    assert!(!split(&p, "main.nx", "2").status.success());
    assert_eq!(fs::read(dir.join("unit0.ll")).unwrap(), before);
    assert_eq!(fs::read(dir.join(".naxus-units")).unwrap(), inventory);
    assert_eq!(fs::read_to_string(dir.join("unit3.ll")).unwrap(), "mine");
    p.write("units/.naxus-units", "invalid");
    assert!(!split(&p, "main.nx", "4").status.success());
    assert_eq!(fs::read(dir.join("unit0.ll")).unwrap(), before);
    assert!(!dir.join(".naxus-emit").exists());
}

#[cfg(unix)]
#[test]
fn split_does_not_follow_an_output_link_or_overwrite_unowned_ir() {
    let p = Project::new("links");
    p.write("main.nx", APP);
    let dir = p.0.join("units");
    fs::create_dir(&dir).unwrap();
    std::os::unix::fs::symlink("../main.nx", dir.join("unit1.ll")).unwrap();
    assert!(!split(&p, "main.nx", "2").status.success());
    assert_eq!(fs::read_to_string(p.0.join("main.nx")).unwrap(), APP);
    assert!(dir.join("unit1.ll").is_symlink());
    assert!(!dir.join("unit0.ll").exists());
    p.write("units/unit0.ll", "existing IR");
    assert!(!split(&p, "main.nx", "2").status.success());
    assert_eq!(
        fs::read_to_string(dir.join("unit0.ll")).unwrap(),
        "existing IR"
    );
}

#[cfg(unix)]
#[test]
fn cache_hit_preserves_identical_output_and_repairs_equal_length_edits() {
    use std::os::unix::fs::MetadataExt;
    let p = Project::new("same-ir");
    p.write("main.nx", APP);
    let run = || {
        let result = Command::new(env!("CARGO_BIN_EXE_naxus"))
            .args([
                "compile",
                "main.nx",
                "--incremental",
                "--timings",
                "-o",
                "app.ll",
            ])
            .current_dir(&p.0)
            .output()
            .unwrap();
        assert!(result.status.success(), "{:?}", result.stderr);
        String::from_utf8(result.stderr).unwrap()
    };
    let output = p.0.join("app.ll");
    assert!(run().contains("cache miss"));
    let expected = fs::read(&output).unwrap();
    let inode = fs::metadata(&output).unwrap().ino();
    assert!(run().contains("cache hit"));
    assert_eq!(inode, fs::metadata(&output).unwrap().ino());
    fs::write(&output, vec![b'x'; expected.len()]).unwrap();
    assert!(run().contains("cache hit"));
    assert_eq!(expected, fs::read(&output).unwrap());
}

#[test]
fn overloaded_calls_in_two_instantiations_emit_distinct_symbols() {
    let project = Project::new("specialized-overloads");
    project.write(
        "main.nx",
        r#"class App {
        choose(x: int): int { return x; }
        choose(x: double): double { return x; }
        select<T>(x: T): T { return this.choose(x); }
        run() {
            let i = this.select(1);
            return this.select(2.0);
        }
    }"#,
    );
    let output = project.run("compile");
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let ir = fs::read_to_string(project.0.join("out/main.ll")).unwrap();
    assert!(ir.contains("call i64 @App_choose.0("));
    assert!(ir.contains("call double @App_choose.1("));
}
