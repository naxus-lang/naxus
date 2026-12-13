//! Tuple 単態化とジェネリック struct の型識別。

use naxus_syntax::{
    TUPLE_BUILTIN, monomorph_struct_name, tuple_monomorph_decl, tuple_monomorph_name,
};

#[test]
fn literal_arguments_distinguish_otherwise_identical_structs() {
    let field = |name: &str| monomorph_struct_name("Field", &[format!("{name:?}"), "int".into()]);
    assert_ne!(field("users"), field("posts"));
}

#[test]
fn tuple_monomorph_name_joins() {
    assert_eq!(
        tuple_monomorph_name(&["int".to_string(), "string".to_string()]),
        "Tuple_int_string"
    );
}

#[test]
fn tuple_decl_fields_are_indexed() {
    let decl = tuple_monomorph_decl(&["int".to_string(), "double".to_string()]).expect("tuple");
    assert_eq!(decl.name, "Tuple_int_double");
    assert_eq!(decl.fields[0].name, "_0");
    assert_eq!(decl.fields[0].type_name, "int");
    assert_eq!(decl.fields[1].name, "_1");
    assert_eq!(decl.fields[1].type_name, "double");
}

#[test]
fn tuple_builtin_name() {
    assert_eq!(TUPLE_BUILTIN, "Tuple");
}
