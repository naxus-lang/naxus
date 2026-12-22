use super::{DiStorage, emit_module};
use naxus_syntax::ast::{FileDecl, Program, TopLevel};
use naxus_syntax::{load_program, parse_source_file};
use std::io::Write;
use std::process::{Command, Stdio};

fn example() -> Program {
    let mut program = load_program(&crate::workspace().join("examples/pg/main.nx")).unwrap();
    // A nonzero offset catches accidental reliance on the first word of a class.
    replace_class(
        &mut program,
        &include_str!("../../../../packages/@naxus/db/pg.nx").replace(
            "private handle:",
            "private counter: double; private handle:",
        ),
    );
    program
}

fn replace_class(program: &mut Program, source: &str) {
    let FileDecl::Class(class) = parse_source_file(source).unwrap().decl else {
        panic!()
    };
    let item = program
        .items
        .iter_mut()
        .find(|i| matches!(i, TopLevel::Class(c) if c.name == class.name))
        .unwrap();
    let mut class = class;
    naxus_syntax::load::bind_constants(&mut class, &program.imported_module_bindings).unwrap();
    *item = TopLevel::Class(class);
}

#[test]
fn query_is_folded_from_the_library_body_and_never_crosses_ffi() {
    let mut p = example();
    replace_class(
        &mut p,
        &include_str!("../../../../packages/@naxus/db/pg-query.nx").replace(
            "this.table.sqlIdentifier.replaceAll('\"', '\"\"') + '\"'",
            "this.table.sqlIdentifier.replaceAll('\"', '\"\"') + '\" LIMIT 2'",
        ),
    );
    replace_class(
        &mut p,
        &include_str!("../../../../examples/pg/pg-service.nx").replace(
            "let b = this.pg.from(users).select(users.id, users.name)",
            "let b = this.pg.from(users).select(users.name)",
        ),
    );
    for mode in [DiStorage::Arena, DiStorage::Stack] {
        let ir = emit_module(&p, mode).unwrap();
        assert!(ir.contains(r#"SELECT \22id\22, \22name\22 FROM \22users\22 LIMIT 2"#));
        assert!(ir.contains(r#"SELECT \22name\22 FROM \22users\22 LIMIT 2"#));
        assert_eq!(ir.matches("call ptr @Pg_queryRows.generic.").count(), 2);
        assert!(ir.contains("call ptr @PgRows_read.generic."));
        assert!(!ir.contains("call ptr @naxus_json_parse("));
        let probe = ir
            .split("define double @PgService_probe(")
            .nth(1)
            .unwrap()
            .split("\n}")
            .next()
            .unwrap();
        // The failed second query releases the first list. Normal return owns both.
        assert_eq!(probe.matches("call void @naxus_list_ptr_free(").count(), 3);
        assert!(
            probe.find("call void @naxus_console_log_string(").unwrap()
                < probe.rfind("call void @naxus_list_ptr_free(").unwrap()
        );
        assert!(!probe.contains("@PQfinish"));
        assert_eq!(ir.matches("declare ptr @PQconnectdb(ptr)").count(), 1);
        assert!(ir.contains("%Pg = type { double, ptr, ptr, ptr }"));
        assert!(!ir.contains("naxus_pg_"));
        assert!(!ir.contains("%PgQuery"));
        assert!(!ir.contains("@Pg_from("));
        assert!(!ir.contains("naxus_runtime_abort"));
    }
}

#[test]
fn discarded_query_result_drops_before_the_next_expression() {
    let mut p = example();
    replace_class(
        &mut p,
        "class PgService {
          constructor(private pg: Pg) {}
          probe() {
            this.pg.from(Tables.users).select(Tables.users.name).many();
            return this.pg.scalar(\"SELECT 1\");
          }
        }",
    );
    let ir = emit_module(&p, DiStorage::Arena).unwrap();
    let probe = ir
        .split("define double @PgService_probe(")
        .nth(1)
        .unwrap()
        .split("\n}")
        .next()
        .unwrap();
    let drop = probe.rfind("call void @naxus_list_ptr_free(").unwrap();
    assert!(drop < probe.find("call double @Pg_scalar(").unwrap());
    assert!(!probe.contains("@PQfinish"));
}

#[test]
fn unhandled_query_statements_are_not_silently_erased() {
    let mut p = example();
    replace_class(
        &mut p,
        &include_str!("../../../../packages/@naxus/db/pg-query.nx")
            .replace("return this;", "console.log(1.0); return this;"),
    );
    let err = emit_module(&p, DiStorage::Arena).unwrap_err();
    assert!(err.contains("コンパイル時のフィールド代入"), "{err}");
}

#[test]
#[ignore = "requires the socket supplied by mise run aot-pg-isolated"]
fn pg_handle_lifecycle() {
    let mut p = example();
    {
        let socket = std::env::var("NAXUS_TEST_PG_SOCKET").expect("run via aot-pg-isolated");
        replace_class(
            &mut p,
            &format!(
                r#"class PgSettings {{
            conninfo() {{ return "host={socket} user=postgres dbname=postgres"; }}
        }}"#
            ),
        );
    }
    replace_class(
        &mut p,
        r#"
        class App {
          constructor(private db: Pg) {}
          run() {
            console.log(this.db.connect(), this.db.connect());
            console.log(this.db.scalar("SELECT 42"));
            console.log(this.db.disconnect());
            console.log(this.db.scalar("SELECT 1"));
            console.log(this.db.disconnect());
            console.log(this.db.connect());
            console.log(this.db.scalar("SELECT 7"));
            return this.db.disconnect();
          }
        }
    "#,
    );
    let output = run_asan(&p);
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let values: Vec<f64> = std::str::from_utf8(&output.stdout)
        .unwrap()
        .split_whitespace()
        .map(|s| s.parse().unwrap())
        .collect();
    assert_eq!(values, [0., 0., 42., 0., -1., 0., 0., 7.]);

    let mut failed = example();
    replace_class(
        &mut failed,
        r#"class PgSettings {
        conninfo() { return "invalid_option=reject_before_connect"; }
    }"#,
    );
    let output = run_asan(&failed);
    assert_eq!(output.status.code(), Some(255));
    assert!(output.stdout.is_empty());
}

#[test]
fn transaction_belongs_to_the_entry_and_wraps_the_service() {
    let ir = emit_module(&example(), DiStorage::Arena).unwrap();
    let entry = function_body(&ir, "App_run.entry");
    let before = entry
        .find("call double @TransactionInterceptor_before(")
        .unwrap();
    let body = entry.find("call double @App_run(").unwrap();
    let after = entry
        .find("call double @TransactionInterceptor_after(")
        .unwrap();
    assert!(before < body && body < after);
    assert!(entry.contains("call double @TransactionInterceptor_error("));
    assert!(!function_body(&ir, "PgService_probe").contains("Interceptor"));
    assert!(ir.contains("call double @Pg_close("));
}

fn function_body<'a>(ir: &'a str, name: &str) -> &'a str {
    ir.split(&format!("define double @{name}("))
        .nth(1)
        .unwrap()
        .split("\n}")
        .next()
        .unwrap()
}

fn run_asan(p: &Program) -> std::process::Output {
    let ir = emit_module(p, DiStorage::Arena).unwrap();
    let bin = std::env::temp_dir().join(format!("naxus-pg-{}", std::process::id()));
    let pg_config = |arg| {
        let output = Command::new("pg_config").arg(arg).output().unwrap();
        assert!(output.status.success());
        String::from_utf8(output.stdout).unwrap().trim().to_string()
    };
    let mut cc = if cfg!(target_os = "macos") {
        let mut cc = Command::new("xcrun");
        cc.arg("clang");
        cc
    } else {
        Command::new("clang")
    };
    let mut clang = cc
        .current_dir(crate::workspace())
        .args([
            "-Wno-override-module",
            "-fsanitize=address",
            "-x",
            "ir",
            "-",
            "-x",
            "c",
        ])
        .args([
            "runtime/naxus_rt.c",
            "runtime/naxus_json.c",
            "runtime/naxus_list.c",
            "runtime/naxus_map.c",
        ])
        .arg(format!("-I{}", pg_config("--includedir")))
        .arg(format!("-L{}", pg_config("--libdir")))
        .args(["-lpq", "-o"])
        .arg(&bin)
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();
    clang
        .stdin
        .take()
        .unwrap()
        .write_all(ir.as_bytes())
        .unwrap();
    assert!(clang.wait().unwrap().success());
    let output = Command::new(&bin).output().unwrap();
    std::fs::remove_file(bin).unwrap();
    output
}
