use super::{DiStorage, emit_module};
use naxus_syntax::ast::{FileDecl, Program, TopLevel};
use naxus_syntax::{load_program, parse_source_file};
use std::io::Write;
use std::path::Path;
use std::process::{Command, Stdio};

fn example() -> Program {
    let mut program =
        load_program(&Path::new(env!("CARGO_MANIFEST_DIR")).join("examples/pg/main.nx")).unwrap();
    // A nonzero offset catches accidental reliance on the first word of a class.
    replace_class(
        &mut program,
        &include_str!("../../stdlib/db/pg.nx").replace(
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
    *item = TopLevel::Class(class);
}

#[test]
fn query_is_folded_from_the_library_body_and_never_crosses_ffi() {
    let mut p = example();
    replace_class(
        &mut p,
        &include_str!("../../stdlib/db/pg-query.nx").replace(
            "this.table.sqlIdentifier + '\"'",
            "this.table.sqlIdentifier + '\" LIMIT 2'",
        ),
    );
    replace_class(
        &mut p,
        &include_str!("../../examples/pg/pg-service.nx").replace(
            "let b = this.pg.from(users).select(users.id, users.name)",
            "let b = this.pg.from(users).select(users.name)",
        ),
    );
    for mode in [DiStorage::Arena, DiStorage::Stack] {
        let ir = emit_module(&p, mode).unwrap();
        assert!(ir.contains(r#"SELECT \22id\22, \22name\22 FROM \22users\22 LIMIT 2"#));
        assert!(ir.contains(r#"SELECT \22name\22 FROM \22users\22 LIMIT 2"#));
        assert_eq!(ir.matches("call ptr @Pg_query(").count(), 2);
        assert_eq!(ir.matches("call ptr @naxus_pg_ds_query_json(").count(), 1);
        let probe = ir
            .split("define double @PgService_probe(")
            .nth(1)
            .unwrap()
            .split("\n}")
            .next()
            .unwrap();
        assert_eq!(probe.matches("call void @naxus_list_ptr_free(").count(), 2);
        assert!(
            probe.find("call void @naxus_console_log_string(").unwrap()
                < probe.find("call void @naxus_list_ptr_free(").unwrap()
        );
        assert!(!probe.contains("@naxus_pg_close"));
        assert_eq!(ir.matches("declare ptr @naxus_pg_connect(ptr)").count(), 1);
        assert!(ir.contains("%Pg = type { double, ptr, ptr }"));
        assert!(!ir.contains("naxus_pg_query_"));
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
            this.pg.from(users).select(users.name).many();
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
    let drop = probe.find("call void @naxus_list_ptr_free(").unwrap();
    assert!(drop < probe.find("call double @Pg_scalar(").unwrap());
    assert!(!probe.contains("@naxus_pg_close"));
}

#[test]
fn unhandled_query_statements_are_not_silently_erased() {
    let mut p = example();
    replace_class(
        &mut p,
        &include_str!("../../stdlib/db/pg-query.nx")
            .replace("return this;", "console.log(1.0); return this;"),
    );
    let err = emit_module(&p, DiStorage::Arena).unwrap_err();
    assert!(err.contains("コンパイル時のフィールド代入"), "{err}");
}

#[test]
#[ignore = "requires clang, pg_config and the local PostgreSQL of examples/pg (read only)"]
fn pg_handle_lifecycle() {
    let mut p = example();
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
fn transaction_commits_on_return_and_on_early_return() {
    let ir = emit_module(&example(), DiStorage::Arena).unwrap();
    let probe = function_body(&ir, "PgService_probe");
    let begin = probe.find("call double @Pg_beginRequest(").unwrap();
    let query = probe.find("call ptr @Pg_query(").unwrap();
    let end = probe.find("call double @Pg_endRequest(").unwrap();
    let ret = probe.find("ret double").unwrap();
    assert!(begin < query && end < ret, "{probe}");
    assert!(probe.contains("call double @Pg_endRequest(") && probe.contains(", double 1.0)"));
    assert!(!probe.contains("double 0.0)"));
    assert!(!probe.contains("@PgAdapter_close"));
    assert!(ir.contains("call double @PgAdapter_close(") || ir.contains("@PgAdapter_close"));

    let mut early = example();
    replace_class(
        &mut early,
        r#"class PgService {
          constructor(private pg: Pg) {}
          @Transactional()
          probe() {
            if (this.pg.scalar("SELECT 1") == 0.0) { return 0.0; }
            return 1.0;
          }
        }"#,
    );
    let ir = emit_module(&early, DiStorage::Arena).unwrap();
    let probe = function_body(&ir, "PgService_probe");
    assert_eq!(probe.matches("call double @Pg_endRequest(").count(), 2);
    assert_eq!(probe.matches(", double 1.0)").count(), 2);
    assert!(probe.find("call double @Pg_endRequest(").unwrap() < probe.find("ret double").unwrap());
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
            "runtime/naxus_pg.c",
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
