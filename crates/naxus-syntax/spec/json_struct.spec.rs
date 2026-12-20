//! JSON オブジェクト → struct 正規化（`sem/json.rs`）。

use naxus_syntax::ast::{StructDecl, StructField};
use std::collections::HashMap;

use naxus_syntax::{CoercedField, JsonCoerceError, parse_json_body_for_struct};

fn user_decl() -> StructDecl {
    StructDecl {
        is_view: false,
        variants: Vec::new(),
        application: None,
        decorators: vec![],
        name: "User".to_string(),
        type_params: vec![],
        fields: vec![
            StructField {
                name: "id".to_string(),
                nullable: false,
                type_name: "int".to_string(),
                type_args: vec![],
            },
            StructField {
                name: "nickname".to_string(),
                nullable: true,
                type_name: "string".to_string(),
                type_args: vec![],
            },
        ],
    }
}

#[test]
fn json_keys_are_strings_only_at_object_level() {
    let decls = HashMap::from([("User".to_string(), user_decl())]);
    let v =
        parse_json_body_for_struct(&user_decl(), r#"{ "id": 10, "nickname": "alice" }"#, &decls)
            .unwrap();
    assert_eq!(v[0].1, CoercedField::Int(10));
    assert_eq!(v[1].1, CoercedField::String("alice".to_string()));
}

#[test]
fn json_nested_struct_field() {
    #[allow(clippy::too_many_lines)]
    fn profile_decl() -> naxus_syntax::ast::StructDecl {
        naxus_syntax::ast::StructDecl {
            is_view: false,
            variants: Vec::new(),
            application: None,
            decorators: vec![],
            name: "Profile".to_string(),
            type_params: vec![],
            fields: vec![StructField {
                name: "city".to_string(),
                nullable: false,
                type_name: "string".to_string(),
                type_args: vec![],
            }],
        }
    }
    let user = naxus_syntax::ast::StructDecl {
        is_view: false,
        variants: Vec::new(),
        application: None,
        decorators: vec![],
        name: "User".to_string(),
        type_params: vec![],
        fields: vec![
            StructField {
                name: "id".to_string(),
                nullable: false,
                type_name: "int".to_string(),
                type_args: vec![],
            },
            StructField {
                name: "profile".to_string(),
                nullable: false,
                type_name: "Profile".to_string(),
                type_args: vec![],
            },
        ],
    };
    let decls = HashMap::from([
        ("User".to_string(), user.clone()),
        ("Profile".to_string(), profile_decl()),
    ]);
    let v = parse_json_body_for_struct(
        &user,
        r#"{ "id": 1, "profile": { "city": "Osaka" } }"#,
        &decls,
    )
    .unwrap();
    assert_eq!(
        v[1].1,
        CoercedField::Struct(vec![(
            "city".to_string(),
            CoercedField::String("Osaka".to_string())
        )])
    );
}
