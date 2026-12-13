mod support;

use std::path::PathBuf;

use naxus_syntax::{
    Program, ValType,
    ast::{FileDecl, TopLevel},
    check, load_program, monomorph_struct_name, parse_source_file, resolve,
};
use support::{TempNx, assert_check_err, assert_check_ok};

const PG: &str = include_str!("../../../stdlib/db/pg.nx");
const QUERY: &str = include_str!("../../../stdlib/db/pg-query.nx");

#[test]
fn check_examples_pg_main() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../examples/pg/main.nx");
    assert_check_ok(&root);
}

fn example() -> Program {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../examples/pg/main.nx");
    load_program(&root).unwrap()
}

fn replace_decl(program: &mut Program, text: &str) {
    let FileDecl::Class(mut decl) = parse_source_file(text).unwrap().decl else {
        panic!()
    };
    let item = program
        .items
        .iter_mut()
        .find(|i| matches!(i, TopLevel::Class(c) if c.name == decl.name))
        .unwrap();
    naxus_syntax::load::bind_constants(&mut decl, &program.imported_module_bindings).unwrap();
    *item = TopLevel::Class(decl);
}

fn set_schema(program: &mut Program, text: &str) {
    let (member, init) = parse_source_file(&format!("namespace Tables {{ {text} }}"))
        .unwrap()
        .constants
        .remove(0);
    let name = format!("Tables.{member}");
    let mut export = program.module_exports[0].clone();
    export.init = init;
    export.name = name.clone();
    program.module_exports.retain(|e| e.name != name);
    program.imported_module_bindings.insert(name);
    program.module_exports.push(export);
}

#[test]
fn repeated_projection_keeps_only_the_last_columns() {
    let mut p = example();
    replace_decl(
        &mut p,
        "class PgService {
          constructor(private pg: Pg) {}
          probe() {
            let users = Tables.users;
            let rows = this.pg.from(users).select(users.id).select(users.name).many();
            console.log(rows[0].id);
            return 0.0;
          }
        }",
    );
    let err = check(&mut resolve(&p).unwrap()).unwrap_err().to_string();
    assert!(err.contains("id"), "{err}");
}

#[test]
fn column_types_come_from_the_namespace_declarations_and_name_literal() {
    let mut p = example();
    let schema = include_str!("../../../packages/naxus-db-orm/schema.nx")
        .replace("integer()", "number()")
        .replace("text()", "label()")
        .replace("table<", "define<");
    replace_decl(&mut p, &schema);
    set_schema(
        &mut p,
        r#"const users = Schema.define("people", {
        id: Schema.number(), name: Schema.label()
    });"#,
    );
    let mut di = resolve(&p).unwrap();
    check(&mut di).unwrap();
    let ValType::Struct(table) = &di.imported_globals["Tables.users"] else {
        panic!()
    };
    let fields = &di.structs[table].fields;
    assert_eq!(fields.len(), 3);
    assert_eq!(fields[0].type_name, "string");
    for (field, key, ty) in [(&fields[1], "id", "int"), (&fields[2], "name", "string")] {
        assert_eq!(field.name, key);
        let name = monomorph_struct_name("Column", &["\"people\"".into(), ty.into()]);
        assert_eq!(field.type_name, name);
        assert_eq!(di.structs[&name].fields.len(), 1);
        assert_eq!(di.structs[&name].fields[0].type_name, "int");
    }
    assert!(!di.providers.iter().any(|p| p == "PgQuery" || p == "Schema"));
}

#[test]
fn projection_checks_literal_ownership_even_for_identical_rows() {
    let mut p = example();
    set_schema(
        &mut p,
        r#"const posts = Schema.table("posts", {
        id: Schema.integer(), name: Schema.text()
    });"#,
    );
    for (cols, msg) in [
        ("posts.id", "同じテーブル"),
        ("users.id, posts.name", "同じテーブル"),
        ("users.missing", "missing"),
        ("users.sqlIdentifier", "sqlIdentifier"),
        ("users.id, users.id", "重複"),
    ] {
        replace_decl(
            &mut p,
            &format!(
                "class PgService {{
            constructor(private pg: Pg) {{}}
            probe() {{ let users = Tables.users; let posts = Tables.posts; let a = this.pg.from(users).select({cols}).many(); return 0.0; }}
        }}"
            ),
        );
        let err = check(&mut resolve(&p).unwrap()).unwrap_err().to_string();
        assert!(err.contains(msg), "{cols}: {err}");
    }
}

#[test]
fn projected_layout_depends_on_selected_fields_and_their_order() {
    let mut p = example();
    replace_decl(
        &mut p,
        &PG.replace("from<", "read<")
            .replace("pg: this", "source: this")
            .replace("handle", "socket")
            .replace("query(sql: string)", "fetch(statement: string)")
            .replace(
                "query_json(this.socket, sql)",
                "query_json(this.socket, statement)",
            ),
    );
    replace_decl(
        &mut p,
        &QUERY
            .replace("private pg:", "private source:")
            .replace("this.pg.query(", "this.source.fetch(")
            .replace("select(", "pick(")
            .replace("many()", "rows()"),
    );
    let service = |body: &str| {
        format!(
            "class PgService {{
          constructor(private pg: Pg) {{}}
          probe() {{ let users = Tables.users; {body} return 0.0; }}
        }}"
        )
    };
    replace_decl(
        &mut p,
        &service(
            "let a = this.pg.read(users).pick(users.name).rows();
         let b = this.pg.read(users).pick(users.name, users.id).rows();
         console.log(a[0].name);
         console.log(b[0].id);",
        ),
    );
    let mut di = resolve(&p).unwrap();
    check(&mut di).unwrap();
    for (annotation, columns, msg) in [
        ("UserRow", "users.name", "List<{ name: string }>"),
        (
            "UserRow",
            "users.name, users.id",
            "List<{ name: string, id: int }>",
        ),
        ("users", "users.id, users.name", "具体的な struct"),
    ] {
        replace_decl(
            &mut p,
            &service(&format!(
                "let a: List<{annotation}> = this.pg.read(users).pick({columns}).rows();"
            )),
        );
        let err = check(&mut resolve(&p).unwrap()).unwrap_err().to_string();
        assert!(err.contains(msg), "{err}");
    }
}

#[test]
fn invalid_field_maps_and_ambiguous_schema_fields_fail_before_codegen() {
    for (definitions, msg) in [
        ("id: Schema.integer(), id: Schema.text()", "重複"),
        ("sqlIdentifier: Schema.text()", "重複"),
        ("id: Schema.missing()", "missing"),
        ("id: Schema.integer(1)", "引数なし"),
    ] {
        let mut p = example();
        set_schema(
            &mut p,
            &format!("const users = Schema.table(\"users\", {{ {definitions} }});"),
        );
        let err = resolve(&p).unwrap_err();
        assert!(err.contains(msg), "{definitions}: {err}");
    }
    let schema = include_str!("../../../packages/naxus-db-orm/schema.nx");
    for (from, to, msg) in [
        ("new Column<Name, _>", "new Column<Row, _>", "mapFields"),
        ("_brand: index", "_brand: key", "int"),
        ("new ColumnDef<int>", "new ColumnDef<string>", "戻り型"),
        (
            "return new PgTable",
            "console.log(1.0); return new PgTable",
            "return new",
        ),
    ] {
        let mut p = example();
        replace_decl(&mut p, &schema.replace(from, to));
        let err = resolve(&p).unwrap_err();
        assert!(err.contains(msg), "{to}: {err}");
    }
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
fn query_can_only_borrow_the_factory_receiver() {
    for (pg, query, message) in [
        (
            PG.replace("pg: this", "pg: this.handle"),
            QUERY.into(),
            "this を渡して",
        ),
        (
            PG.replace("pg: this", "pg: this.handle"),
            QUERY.replace("private pg: Pg", "private pg: native"),
            "native を保持できません",
        ),
        (
            PG.replace("pg: this", "pg: this, copy: this.handle"),
            QUERY.replace("private pg:", "private copy: native; private pg:"),
            "native",
        ),
        (
            PG.into(),
            QUERY.replace("this.pg.query", "this.table.query"),
            "this.pg",
        ),
        (
            PG.into(),
            QUERY.replace("let sql =", "this.pg.disconnect(); let sql ="),
            "コンパイル時",
        ),
    ] {
        let mut p = example();
        replace_decl(&mut p, &pg);
        replace_decl(&mut p, &query);
        let err = check(&mut resolve(&p).unwrap()).unwrap_err().to_string();
        assert!(err.contains(message), "{err}");
    }
}

#[test]
fn folded_executor_must_use_the_unique_owner_handle_and_unmodified_sql() {
    for (from, to, message) in [
        (
            "private handle:",
            "private handle: native; private handle:",
            "代入",
        ),
        ("query(sql: string)", "query(sql: double)", "string"),
        (
            "query_json(this.handle, sql)",
            "query_json(this.settings, sql)",
            "Native",
        ),
    ] {
        let mut p = example();
        replace_decl(&mut p, &PG.replace(from, to));
        let err = check(&mut resolve(&p).unwrap()).unwrap_err().to_string();
        assert!(
            err.to_ascii_lowercase()
                .contains(&message.to_ascii_lowercase()),
            "{to}: {err}"
        );
    }
}

#[test]
fn query_executor_symbol_comes_from_the_package_extern() {
    let mut p = example();
    replace_decl(
        &mut p,
        &PG.replace("naxus_pg_ds_query_json", "load_rows_json"),
    );
    let mut renamed = false;
    for item in &mut p.items {
        if let TopLevel::Function(f) = item {
            if f.name == "naxus_pg_ds_query_json" {
                f.name = "load_rows_json".into();
                renamed = true;
            }
        }
    }
    assert!(renamed, "extern が見つかりません");
    let mut di = resolve(&p).unwrap();
    check(&mut di).unwrap();
    assert!(di.extern_fns.contains_key("load_rows_json"));
    assert!(!di.extern_fns.contains_key("naxus_pg_ds_query_json"));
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
             probe() {{ let users = Tables.users; let escaped = {expr}; return 0.0; }} }}"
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
        let mut service = service;
        naxus_syntax::load::bind_constants(&mut service, &p.imported_module_bindings).unwrap();
        *item = TopLevel::Class(service);
        let err = check(&mut resolve(&p).unwrap()).unwrap_err().to_string();
        assert!(err.contains(message), "{expr}: {err}");
    }
}
