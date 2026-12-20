//! struct ジェネリクス単態化のスモーク。

mod support;

use naxus_syntax::ast::{FileDecl, StructDecl, StructField};
use naxus_syntax::{
    check, load_program, monomorph_struct_decl, monomorph_struct_name, parse_source_file, resolve,
};
use support::{TempNx, assert_check_err, assert_check_ok, assert_load_err};

#[test]
fn monomorph_struct_name_joins_args() {
    assert_eq!(
        monomorph_struct_name("Box", &["Point".to_string()]),
        "Box_Point"
    );
}

#[test]
fn monomorph_box_point_field_type() {
    let decl = StructDecl {
        is_view: false,
        variants: Vec::new(),
        application: None,
        decorators: vec![],
        name: "Box".to_string(),
        type_params: vec!["T".to_string()],
        fields: vec![StructField {
            name: "value".to_string(),
            nullable: false,
            type_name: "T".to_string(),
            type_args: vec![],
        }],
    };
    let mono = monomorph_struct_decl(&decl, &["Point".to_string()]).expect("mono");
    assert_eq!(mono.name, "Box_Point");
    assert_eq!(mono.fields[0].type_name, "Point");
}

#[test]
fn parser_struct_type_params() {
    let src = "struct Box<T> { value: T; }";
    let file = parse_source_file(src).expect("parse");
    let FileDecl::Struct(st) = file.decl else {
        panic!("struct expected");
    };
    assert_eq!(st.type_params, vec!["T"]);
}

fn wrapper_project(wrapper: &str, body: &str) -> TempNx {
    let fx = TempNx::new("struct-spread");
    fx.write("user-row.nx", "struct UserRow { id: int; name: string; }");
    fx.write("box.nx", "struct Box<T> { value: T; }");
    fx.write(
        "wrapper.nx",
        &format!("import {{ Box }} from './box.nx';\n{wrapper}"),
    );
    fx.write(
        "main.nx",
        &format!(
            "import {{ UserRow }} from './user-row.nx';
             import {{ Wrapper }} from './wrapper.nx';
             class App {{ run() {{ {body} }} }}"
        ),
    );
    fx
}

fn mapped_wrapper() -> TempNx {
    wrapper_project(
        "struct Wrapper<Row> { enabled: boolean; ...Row: Box<_>; }",
        r#"let w = new Wrapper<UserRow> {
             name: new Box<string> { value: "Alice" },
             enabled: true,
             id: new Box<int> { value: 7 }
           };
           let name = w.name;
           return name.value;"#,
    )
}

#[test]
fn new_wrapper_maps_fields_in_declaration_order() {
    let fx = mapped_wrapper();
    let mut di = resolve(&load_program(&fx.main_path()).unwrap()).unwrap();
    check(&mut di).unwrap();
    let fields = &di.structs["Wrapper_UserRow"].fields;
    assert_eq!(
        fields
            .iter()
            .map(|f| (f.name.as_str(), f.type_name.as_str()))
            .collect::<Vec<_>>(),
        [
            ("enabled", "boolean"),
            ("id", "Box_int"),
            ("name", "Box_string")
        ]
    );
    assert!(fields.iter().all(|f| f.type_args.is_empty()));
    assert_eq!(di.structs["Box_int"].fields[0].type_name, "int");
    assert_eq!(di.structs["Box_string"].fields[0].type_name, "string");
}

#[test]
#[ignore = "mise run build 後、clang が使える環境で実行"]
fn new_wrapper_aot() {
    use std::path::Path;
    use std::process::Command;

    let fx = mapped_wrapper();
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
    let ir = fx.dir.join("main.ll");
    let bin = fx.dir.join("main");
    assert!(
        Command::new(root.join("target/debug/naxus"))
            .arg("compile")
            .arg(fx.main_path())
            .arg("-o")
            .arg(&ir)
            .status()
            .unwrap()
            .success()
    );
    let mut clang = if cfg!(target_os = "macos") {
        let mut cmd = Command::new("xcrun");
        cmd.arg("clang");
        cmd
    } else {
        Command::new("clang")
    };
    assert!(
        clang
            .arg("-Wno-override-module")
            .arg(&ir)
            .arg(root.join("runtime/naxus_rt.c"))
            .arg("-o")
            .arg(&bin)
            .status()
            .unwrap()
            .success()
    );
    let output = Command::new(bin).output().unwrap();
    assert!(output.status.success());
    assert_eq!(String::from_utf8(output.stdout).unwrap().trim(), "Alice");
}

#[test]
fn namespace_infers_fields_without_a_query_or_database_package() {
    let fx = TempNx::new("header");
    fx.write("kind.nx", "struct Kind<T> { code: int; }");
    fx.write("cell.nx", "struct Cell<N, T> { key: string; }");
    fx.write(
        "kinds.nx",
        "import { Kind } from './kind.nx'; struct Kinds<R> { ...R: Kind<_>; }",
    );
    fx.write(
        "header.nx",
        "import { Cell } from './cell.nx'; struct Header<N, R> { title: N; ...R: Cell<N, _>; }",
    );
    fx.write(
        "sheet.nx",
        "import { Kind } from './kind.nx';
         import { Kinds } from './kinds.nx';
         import { Cell } from './cell.nx';
         import { Header } from './header.nx';
         namespace Sheet {
           flag(): Kind<boolean> { return new Kind<boolean> { code: 1 }; }
           make<N, R>(title: N, data: Kinds<R>): Header<N, R> {
             return new Header<N, R> {
               title: title,
               ...data.mapFields((k, v, i) => new Cell<N, _> { key: k })
             };
           }
         }",
    );
    fx.write(
        "tasks.nx",
        r#"import { Sheet } from './sheet.nx';
           namespace Tasks { const tasks = Sheet.make("A, B", { done: Sheet.flag() }); }"#,
    );
    fx.write(
        "main.nx",
        "import { Tasks } from './tasks.nx'; class App { run() { return 0.0; } }",
    );
    let mut di = resolve(&load_program(&fx.main_path()).unwrap()).unwrap();
    check(&mut di).unwrap();
    let header = &di.structs[&di.module_globals["Tasks.tasks"].descriptor];
    assert_eq!(header.fields[1].name, "done");
    assert_eq!(
        header.fields[1].type_name,
        naxus_syntax::monomorph_struct_name("Cell", &["\"A, B\"".into(), "boolean".into()])
    );
}

#[test]
fn nested_template_arguments_and_explicit_new_use_the_same_types() {
    let fx = wrapper_project(
        "struct Wrapper<Row> { ...Row: Box<Box<_>>; }",
        "let w = new Wrapper<UserRow> {
           id: new Box<Box<int>> { value: new Box<int> { value: 7 } }
         };
         return 0.0;",
    );
    fx.write("user-row.nx", "struct UserRow { id: int; }");
    let mut di = resolve(&load_program(&fx.main_path()).unwrap()).unwrap();
    check(&mut di).unwrap();
    assert_eq!(
        di.structs["Wrapper_UserRow"].fields[0].type_name,
        "Box_Box_int"
    );
    assert_eq!(di.structs["Box_Box_int"].fields[0].type_name, "Box_int");
}

#[test]
fn plain_spread_preserves_nullable_fields_and_mixes_with_generic_fields() {
    let fx = wrapper_project(
        "struct Wrapper<Row> { ...Row; extra: Box<int>; }",
        "let w = new Wrapper<UserRow> { id: 7, name: null, extra: new Box<int> { value: 3 } };
         return 0.0;",
    );
    fx.write("user-row.nx", "struct UserRow { id: int; name?: string; }");
    assert_check_ok(&fx.main_path());
}

#[test]
fn concrete_struct_fields_are_materialized_and_checked_for_indirect_cycles() {
    let fx = wrapper_project("struct Wrapper { data: Box<UserRow>; }", "return 0.0;");
    let di = resolve(&load_program(&fx.main_path()).unwrap()).unwrap();
    let field = &di.structs["Wrapper"].fields[0];
    assert_eq!(field.type_name, "Box_UserRow");
    assert!(field.type_args.is_empty());
    assert_eq!(di.structs["Box_UserRow"].fields[0].type_name, "UserRow");

    fx.write(
        "wrapper.nx",
        "import { Box } from './box.nx'; struct Wrapper { data: Box<Wrapper>; }",
    );
    assert_load_err(&fx.main_path(), &["Wrapper", "循環"]);
}

#[test]
fn spread_rejects_duplicate_fields_in_either_order() {
    for fields in ["id: int; ...Row;", "...Row: Box<_>; id: int;"] {
        let fx = wrapper_project(
            &format!("struct Wrapper<Row> {{ {fields} }}"),
            "let w = new Wrapper<UserRow> { id: 1 }; return 0.0;",
        );
        assert_check_err(&fx.main_path(), &["Wrapper", "id", "重複"]);
    }
}

#[test]
fn two_spreads_cannot_introduce_the_same_field() {
    let fx = wrapper_project(
        "struct Wrapper<A, B> { ...A; ...B: Box<_>; }",
        "let w = new Wrapper<UserRow, UserRow> { id: 1 }; return 0.0;",
    );
    assert_check_err(&fx.main_path(), &["Wrapper", "id", "重複"]);
}

#[test]
fn mapped_field_rejects_the_wrong_type_argument() {
    let fx = wrapper_project(
        "struct Wrapper<Row> { ...Row: Box<_>; }",
        r#"let w = new Wrapper<UserRow> {
             id: new Box<string> { value: "wrong" },
             name: new Box<string> { value: "Alice" }
           };
           return 0.0;"#,
    );
    assert_check_err(&fx.main_path(), &["id", "Box_int", "Box_string"]);
}

#[test]
fn spread_requires_struct_argument() {
    let fx = wrapper_project(
        "struct Wrapper<Row> { ...Row; }",
        "let w = new Wrapper<int> { id: 1 }; return 0.0;",
    );
    assert_check_err(&fx.main_path(), &["...Row", "struct", "int"]);
}

#[test]
fn invalid_templates_are_rejected_even_without_instantiation() {
    for (field, message) in [
        ("...Other;", "型パラメータ"),
        ("...Row: Missing<_>;", "Missing"),
        ("...Row: Box<int>;", "_"),
        ("...Row: Box<Row, _>;", "型引数"),
        ("field: Box<Missing>;", "Missing"),
        ("field: Box;", "型引数"),
        ("field: Wrapper<Row>;", "循環"),
    ] {
        let fx = wrapper_project(&format!("struct Wrapper<Row> {{ {field} }}"), "return 0.0;");
        assert_load_err(&fx.main_path(), &["Wrapper", message]);
    }
}

#[test]
fn entry_and_injected_dependencies_must_be_classes() {
    for kind in ["object", "namespace"] {
        let fx = TempNx::new("di-kind");
        fx.write(
            "main.nx",
            &format!("{kind} App {{ run() {{ return 0.0; }} }}"),
        );
        assert_load_err(&fx.main_path(), &["class App"]);
        fx.write(
            "service.nx",
            &format!("{kind} Service {{ run() {{ return 0.0; }} }}"),
        );
        fx.write(
            "main.nx",
            "import { Service } from './service.nx';
             class App { constructor(private service: Service) {} run() { return 0.0; } }",
        );
        let reason = if kind == "object" {
            "DI で共有"
        } else {
            "注入"
        };
        assert_load_err(&fx.main_path(), &[kind, "Service", reason]);
    }
}
