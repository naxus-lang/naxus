mod support;

use std::path::PathBuf;

use naxus_syntax::{
    ast::{FileDecl, TopLevel},
    check, load_program, parse_source_file, resolve,
};
use support::{assert_check_err, assert_check_ok, TempNx};

#[test]
fn check_examples_pg_main() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../examples/pg/main.nx");
    assert_check_ok(&root);
}

#[test]
fn native_and_class_are_not_interchangeable() {
    let tmp = TempNx::new("native-class");
    tmp.write(
        "test-ffi.nx",
        "extern function open(): native; extern function close(h: native): double;",
    );
    for (body, message) in [
        ("make(): App { return open(); }", "宣言"),
        ("bad() { return close(this); }", "引数"),
        ("bad() { this.handle = this; return 0.0; }", "代入"),
    ] {
        let main = tmp.write(
            "main.nx",
            &format!(
                "import {{ open, close }} from './test-ffi.nx';
             class App {{ private handle: native; {body} run() {{ return 0.0; }} }}"
            ),
        );
        assert_check_err(&main, &[message]);
    }
}

#[test]
fn no_query_or_handle_can_escape_to_the_application() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../examples/pg/main.nx");
    let program = load_program(&root).unwrap();
    for (expr, message) in [
        ("this.pg.from(users)", ".many()"),
        ("this.pg.from(users).select(users.id)", ".many()"),
        ("this.pg.handle", "private native"),
        ("naxus_pg_close(this.pg)", "引数"),
    ] {
        let mut p = program.clone();
        let FileDecl::Class(service) = parse_source_file(&format!(
            "class PgService {{ constructor(private pg: Pg) {{}}
             probe() {{ let escaped = {expr}; return 0.0; }} }}"
        ))
        .unwrap()
        .decl
        else {
            unreachable!()
        };
        let item = p
            .items
            .iter_mut()
            .find(|i| matches!(i, TopLevel::Class(c) if c.name == "PgService"))
            .unwrap();
        *item = TopLevel::Class(service);
        let err = check(&mut resolve(&p).unwrap()).unwrap_err().to_string();
        assert!(err.contains(message), "{expr}: {err}");
    }
}
