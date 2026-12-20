mod support;

use std::path::PathBuf;

use naxus_syntax::{
    ast::{FileDecl, TopLevel},
    check, load_program, parse_source_file, resolve,
};
use support::assert_check_ok;

fn example() -> naxus_syntax::Program {
    let root =
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../examples/projection/main.nx");
    load_program(&root).unwrap()
}

#[test]
fn helper_method_does_not_block_a_folded_projection() {
    let root =
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../examples/projection/main.nx");
    assert_check_ok(&root);
}

#[test]
fn mixed_tables_and_duplicate_columns_are_rejected() {
    let tags = r#"import { Schema } from '@naxus/orm/schema.nx';
namespace Tables { const tags = Schema.table("tags", { label: Schema.text() }); }
"#;
    for (select, message) in [
        ("users.id, tags.label", "同じテーブル"),
        ("users.id, users.id", "重複"),
    ] {
        let mut p = example();
        let (member, init) = parse_source_file(tags).unwrap().constants.remove(0);
        let name = format!("Tables.{member}");
        let mut export = p.module_exports[0].clone();
        export.name = name.clone();
        export.init = init;
        p.imported_module_bindings.insert(name);
        p.module_exports.push(export);
        let FileDecl::Class(app) = parse_source_file(&format!(
            "class App {{
               constructor(private maker: Maker) {{}}
               run() {{
                 let users = Tables.users; let tags = Tables.tags;
                 return this.maker.open(users).select({select}).finish();
               }}
             }}"
        ))
        .unwrap()
        .decl
        else {
            panic!()
        };
        let item = p
            .items
            .iter_mut()
            .find(|i| matches!(i, TopLevel::Class(c) if c.name == "App"))
            .unwrap();
        let mut app = app;
        naxus_syntax::load::bind_constants(&mut app, &p.imported_module_bindings).unwrap();
        *item = TopLevel::Class(app);
        let err = check(&mut resolve(&p).unwrap()).unwrap_err().to_string();
        assert!(err.contains(message), "{select}: {err}");
    }
}
