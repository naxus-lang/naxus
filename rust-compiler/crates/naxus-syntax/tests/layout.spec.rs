mod support;
use naxus_syntax::{
    diagnostic::analyze_file,
    layout::{I686, compute},
};
use support::TempNx;

#[test]
fn target_recalculation_never_reuses_host_offsets() {
    let t = TempNx::new("layout");
    t.write(
        "row.nx",
        "struct Row { a: u8; n: int; text: string; flag?: boolean; }",
    );
    let main = t.write(
        "main.nx",
        "import { Row } from './row.nx'; class App { run(){return 0.0;} }",
    );
    let (_, di) = analyze_file(&main, |_| {}).unwrap();
    let row = &di.layouts["Row"];
    assert_eq!((row.size, row.align), (32, 8));
    assert_eq!(
        row.fields.iter().map(|f| f.offset).collect::<Vec<_>>(),
        [0, 8, 16, 24]
    );
    assert_eq!(row.fields[3].value_offset, 25);
    let table = compute(&di, I686).unwrap();
    let row = &table["Row"];
    assert_eq!((row.size, row.align), (20, 4));
    assert_eq!(
        row.fields.iter().map(|f| f.offset).collect::<Vec<_>>(),
        [0, 4, 12, 16]
    );
}

#[test]
fn owned_paths_use_declaration_ids_and_payloads_inherit_alignment() {
    let t = TempNx::new("paths");
    t.write("wide.nx",r#"@decorator() class Wide { constructor(private n:int){} describe(){return new Role { layout:"alignment" };} }"#);
    t.write(
        "inner.nx",
        "import { Wide } from './wide.nx'; @Wide(16) struct Inner { flag?: int; text: string; }",
    );
    t.write(
        "choice.nx",
        "import { Inner } from './inner.nx'; enum Choice { None; Item(Inner); }",
    );
    t.write("row.nx","import { Inner } from './inner.nx'; import { Choice } from './choice.nx'; struct Row { inner: Inner; value: Choice; }");
    let main = t.write(
        "main.nx",
        "import { Row } from './row.nx'; class App { run(){return 0.0;} }",
    );
    let (_, di) = analyze_file(&main, |_| {}).unwrap();
    let choice = &di.layouts["Choice"];
    assert_eq!(
        (choice.size, choice.align, choice.payload_size),
        (48, 16, 32)
    );
    assert_eq!(di.layouts["Row"].size, 80);
    assert_eq!(di.ownership.fields["Row"][0].0, [0, 1]);
    assert_eq!(di.ownership.fields["Row"][1].0, [1]);
}

#[test]
fn invalid_queries_are_diagnosed_before_ir() {
    let t = TempNx::new("queries");
    t.write("row.nx", "struct Row { n: int; }");
    for (query, expected) in [
        ("sizeOf<Missing>()", "Missing"),
        ("sizeOf<Row>(1)", "引数"),
        ("alignOf<Row,int>()", "型を 1 個"),
        ("offsetOf<Row>(name)", "文字列リテラル"),
        ("offsetOf<Row>(\"missing\")", "missing"),
        ("offsetOf<int>(\"n\")", "struct"),
        ("sizeOf<Array<int, 999999>>()", "65536"),
        ("sizeOf<App>()", "App"),
    ] {
        let main=t.write("main.nx",&format!("import {{ Row }} from './row.nx';\nclass App {{ run(){{ let name = \"n\"; console.log({query}); return 0.0; }} }}"));
        let e = analyze_file(&main, |_| {}).unwrap_err();
        assert!(e.message.contains(expected), "{query}: {e}");
        assert_eq!(e.line, Some(2), "{query}");
    }
}

#[test]
fn layout_roles_validate_operands_and_compatibility() {
    let t = TempNx::new("roles");
    t.write(
        "align.nx",
        include_str!("../../../../packages/@naxus/memory/align.nx"),
    );
    t.write(
        "repr.nx",
        include_str!("../../../../packages/@naxus/memory/repr.nx"),
    );
    let main = t.write(
        "main.nx",
        "import { Row } from './row.nx'; class App { run(){return 0.0;} }",
    );
    for (attrs, field) in [
        ("@Align(3)", "int"),
        ("@Align(4)", "int"),
        ("@Align(0)", "u8"),
        ("@Align(128)", "int"),
        ("@Align(16) @Align(16)", "int"),
        ("@Repr(\"Rust\")", "int"),
        ("@Repr(\"C\")", "string"),
        ("@Repr(\"C\")", "boolean"),
        ("@Repr(\"C\")", "Array<u8, 0>"),
    ] {
        t.write("row.nx",&format!("import {{ Repr }} from './repr.nx'; import {{ Align }} from './align.nx'; {attrs} struct Row {{ a: {field}; }}"));
        let e = analyze_file(&main, |_| {}).unwrap_err();
        assert!(
            e.message.contains("配置指定")
                || e.message.contains("アラインメント")
                || e.message.contains("C 互換"),
            "{attrs}: {e}"
        );
    }
}
