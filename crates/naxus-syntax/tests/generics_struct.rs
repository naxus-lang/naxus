//! struct ジェネリクス単態化のスモーク。

use naxus_syntax::ast::{FileDecl, StructDecl, StructField};
use naxus_syntax::{monomorph_struct_decl, monomorph_struct_name, parse_source_file};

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