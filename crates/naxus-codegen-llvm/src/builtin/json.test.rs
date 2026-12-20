use std::collections::HashMap;

use super::*;
use naxus_syntax::DecoratorArtifacts;
use naxus_syntax::ast::StructDecl;
use naxus_syntax::di::ResolvedDi;

fn test_di(row: StructDecl) -> ResolvedDi {
    ResolvedDi {
        parallel: vec![],
        views: Default::default(),
        layouts: Default::default(),
        ownership: Default::default(),
        classes: HashMap::new(),
        structs: HashMap::from([(row.name.clone(), row)]),
        native_releases: Default::default(),
        extern_fns: HashMap::new(),
        providers: vec![],
        scope_providers: Default::default(),
        entry_class: "App".to_string(),
        entry_method: "run".to_string(),
        decorator_artifacts: DecoratorArtifacts::default(),
        module_globals: HashMap::new(),
        imported_globals: HashMap::new(),
        warnings: vec![],
    }
}

fn collections_row() -> StructDecl {
    StructDecl {
        is_view: false,
        variants: Vec::new(),
        application: None,
        decorators: vec![],
        name: "Row".to_string(),
        type_params: vec![],
        fields: vec![
            StructField {
                name: "tags".to_string(),
                nullable: true,
                type_name: "List".to_string(),
                type_args: vec!["string".to_string()],
            },
            StructField {
                name: "meta".to_string(),
                nullable: true,
                type_name: "Map".to_string(),
                type_args: vec!["string".to_string(), "string".to_string()],
            },
        ],
    }
}

#[test]
fn emit_decode_ir_for_list_and_map_fields() {
    let row = collections_row();
    let name = row.name.clone();
    let di = test_di(row);
    let mut out = String::new();
    emit_json_decode_functions(&mut out, &di, &BTreeSet::from([name])).expect("emit");
    assert!(out.contains("@naxus_json_value_as_array"));
    assert!(out.contains("@naxus_list_string_new"));
    assert!(out.contains("@naxus_json_fill_list_string"));
    assert!(out.contains("@naxus_json_fill_map_string"));
    assert!(out.contains("define i8 @naxus_json_decode_Row"));
}

#[test]
fn pg_list_transfers_ownership_only_after_successful_push() {
    let di = test_di(collections_row());
    let mut out = String::new();
    emit_json_list_fill_functions(&mut out, &di, &BTreeSet::new()).unwrap();
    assert!(out.is_empty());
    emit_json_list_fill_functions(&mut out, &di, &BTreeSet::from(["Row".into()])).unwrap();
    assert_eq!(
        out.matches("declare i32 @naxus_list_ptr_try_push").count(),
        1
    );
    assert!(out.contains("br i1 %no_list, label %fail, label %start"));
    assert!(out.contains("br i1 %no_row, label %drop_list, label %decode"));
    assert!(out.contains("br i1 %de, label %drop_row, label %push"));
    assert!(out.contains("call i32 @naxus_list_ptr_try_push(ptr %list, ptr %row)"));
    assert!(out.contains("br i1 %ok, label %loop, label %drop_row"));
    assert!(out.contains("done:\n  ret ptr %list"));
    assert!(out.contains(
        "drop_row:\n  call void @naxus_drop_fields_Row(ptr %row)\n  call void @free(ptr %row)\n  br label %drop_list"
    ));
    assert!(out.contains(
        "drop_list:\n  call void @naxus_list_ptr_free(ptr %list, ptr @naxus_drop_fields_Row)"
    ));
}

#[test]
fn nested_destinations_have_local_indices_and_unique_labels() {
    let mut row = collections_row();
    let nested = StructDecl {
        is_view: false,
        variants: Vec::new(),
        application: None,
        name: "Inner".into(),
        fields: std::mem::take(&mut row.fields),
        ..row.clone()
    };
    for nullable in [false, true] {
        row.fields.push(StructField {
            name: if nullable { "optional" } else { "required" }.into(),
            nullable,
            type_name: nested.name.clone(),
            type_args: vec![],
        });
    }
    let mut di = test_di(row);
    di.structs.insert(nested.name.clone(), nested);
    let mut out = String::new();
    emit_json_decode_object_functions(&mut out, &di, &BTreeSet::from(["Row".into()])).unwrap();
    // Row = { Inner, present, Inner }. Both children have local slots 1 and 3.
    for index in [0, 1, 2] {
        assert!(out.contains(&format!(
            "getelementptr %Row, ptr %out, i32 0, i32 {index}\n"
        )));
    }
    for field in [0, 1] {
        for index in [1, 3] {
            assert!(out.contains(&format!(
                "getelementptr %Inner, ptr %dest_obj_{field}, i32 0, i32 {index}\n"
            )));
        }
    }
    assert_eq!(out.matches("ptr @naxus.json.key.Inner.0)").count(), 2);
}

#[test]
fn partially_decoded_fields_are_safe_to_drop() {
    let mut row = collections_row();
    row.fields.push(StructField {
        name: "ids".into(),
        nullable: false,
        type_name: "List".into(),
        type_args: vec!["int".into()],
    });
    for nullable in [false, true] {
        row.fields.push(StructField {
            name: if nullable { "alias" } else { "name" }.into(),
            nullable,
            type_name: "string".into(),
            type_args: vec![],
        });
    }
    let di = test_di(row);
    let structs = BTreeSet::from(["Row".into()]);
    let mut body = String::new();
    let mut obj = String::new();
    emit_json_decode_functions(&mut body, &di, &structs).unwrap();
    emit_json_decode_object_functions(&mut obj, &di, &structs).unwrap();
    assert!(body.contains("drop_root:\n  call void @naxus_json_free(ptr %root)"));
    assert!(!obj.contains("call void @naxus_json_free"));
    for ir in [body, obj] {
        assert!(ir.contains("entry:\n  store %Row zeroinitializer, ptr %out"));
        for (handle, fill) in [
            ("%lst_0", "list_string"),
            ("%mmap_2", "map_string"),
            ("%lst_4", "list_int"),
        ] {
            let store = ir.find(&format!("store ptr {handle},")).unwrap();
            let fill = ir
                .find(&format!("call i32 @naxus_json_fill_{fill}"))
                .unwrap();
            assert!(store < fill);
        }
        assert!(ir.contains("call i64 @naxus_list_string_len(ptr %lst_0)"));
        assert!(ir.contains("call i64 @naxus_list_int_len(ptr %lst_4)"));
        for slot in [5, 6] {
            assert!(ir.contains(&format!("icmp eq ptr %snew_{slot}, null")));
            assert!(ir.contains(&format!("store ptr %snew_{slot}, ptr %sval_{slot}")));
        }
    }
}
