//! Third-party `pgTable(...)` のコンパイル時テーブル登録。

use std::collections::HashMap;

use crate::ast::{Expr, ModuleExport, StructDecl, StructField, TopLevel};
use crate::sem::decorators::DecoratorArtifacts;
use crate::sem::pg_catalog::{
    column_brand_type_name, ColumnBrandMeta, TableCatalogEntry, TableColumn,
};
use crate::sem::generics::monomorph_struct_name;
use crate::sem::types::ValType;

const PG_TABLE_FN: &str = "pgTable";
const INTEGER_FN: &str = "integer";
const TEXT_FN: &str = "text";
const SELECT_ROW_STRUCT: &str = "SelectRow";

fn err(msg: impl Into<String>) -> String {
    msg.into()
}


fn string_lit(expr: &Expr) -> Option<&str> {
    let Expr::String(s) = expr else {
        return None;
    };
    Some(s.as_str())
}

fn column_type_from_builder(call: &Expr) -> Result<String, String> {
    let Expr::Call { callee, args } = call else {
        return Err(err("列定義は integer() / text() の呼び出しです"));
    };
    let name = callee.as_str();
    if !args.is_empty() {
        return Err(err(format!("`{name}()` に引数は付けられません")));
    }
    match name {
        INTEGER_FN => Ok("int".to_string()),
        TEXT_FN => Ok(crate::sem::types::PRIMITIVE_STRING.to_string()),
        _ => Err(err(format!(
            "未知の列ビルダーです: {name}（integer / text のみ）"
        ))),
    }
}

fn columns_from_anon(expr: &Expr) -> Result<Vec<(String, String)>, String> {
    let Expr::AnonStructLit { fields } = expr else {
        return Err(err("pgTable の第2引数は `{ id: integer(), … }` です"));
    };
    if fields.is_empty() {
        return Err(err("pgTable に列が 1 個もありません"));
    }
    let mut columns = Vec::with_capacity(fields.len());
    for (name, init) in fields {
        let type_name = column_type_from_builder(init)?;
        columns.push((name.clone(), type_name));
    }
    Ok(columns)
}

fn select_row_struct(table_handle: &str, columns: &[(String, String)]) -> StructDecl {
    StructDecl {
        decorators: Vec::new(),
        name: monomorph_struct_name(SELECT_ROW_STRUCT, &[table_handle.to_string()]),
        type_params: Vec::new(),
        fields: columns
            .iter()
            .map(|(name, ty)| StructField {
                name: name.clone(),
                nullable: false,
                type_name: ty.clone(),
                type_args: Vec::new(),
            })
            .collect(),
    }
}

fn table_descriptor_struct(table_handle: &str, columns: &[(String, String)]) -> StructDecl {
    StructDecl {
        decorators: Vec::new(),
        name: table_handle.to_string(),
        type_params: Vec::new(),
        fields: columns
            .iter()
            .map(|(name, ty)| StructField {
                name: name.clone(),
                nullable: false,
                type_name: column_brand_type_name(table_handle, name),
                type_args: Vec::new(),
            })
            .collect(),
    }
}

/// `Program.module_exports` の `pgTable` を catalog / struct に反映する。
pub fn register_pg_tables(
    module_exports: &[ModuleExport],
    structs: &mut HashMap<String, StructDecl>,
    artifacts: &mut DecoratorArtifacts,
    globals: &mut HashMap<String, ValType>,
) -> Result<(), String> {
    for export in module_exports {
        let Expr::Call { callee, args } = &export.init else {
            return Err(format!(
                "{}: トップレベル let の初期化は pgTable(...) のみ対応しています",
                export.source.display()
            ));
        };
        if callee.as_str() != PG_TABLE_FN {
            return Err(format!(
                "{}: 未知のトップレベル初期化 `{callee}`（pgTable のみ）",
                export.source.display()
            ));
        }
        if args.len() != 2 {
            return Err(format!(
                "{}: pgTable の引数は 2 個です（テーブル名 string, 列オブジェクト）",
                export.source.display()
            ));
        }
        let sql_table = string_lit(&args[0])
            .ok_or_else(|| format!("{}: pgTable の第1引数は string リテラルです", export.source.display()))?;
        if sql_table != export.name {
            return Err(format!(
                "{}: pgTable のテーブル名 `{sql_table}` と let 名 `{}` は一致させてください",
                export.source.display(),
                export.name
            ));
        }
        let columns = columns_from_anon(&args[1])?;
        if artifacts
            .table_catalog
            .iter()
            .any(|e| e.sql_table == sql_table || e.handle_ident == export.name)
        {
            return Err(format!("テーブル `{sql_table}` は既に登録されています"));
        }
        let table_columns: Vec<TableColumn> = columns
            .iter()
            .map(|(name, ty)| TableColumn {
                name: name.clone(),
                type_name: ty.clone(),
                nullable: false,
            })
            .collect();
        for (col_name, ty) in &columns {
            let brand = column_brand_type_name(sql_table, col_name);
            artifacts.column_brands.insert(
                brand.clone(),
                ColumnBrandMeta {
                    sql_table: sql_table.to_string(),
                    column: col_name.clone(),
                    value_type_name: ty.clone(),
                    nullable: false,
                },
            );
        }
        let row_struct = select_row_struct(sql_table, &columns);
        let synthesized_row = row_struct.name.clone();
        let row_name = synthesized_row.clone();
        let descriptor = table_descriptor_struct(sql_table, &columns);
        structs.insert(descriptor.name.clone(), descriptor);
        if !structs.contains_key(&synthesized_row) {
            structs.insert(synthesized_row.clone(), row_struct);
        }
        artifacts.table_catalog.push(TableCatalogEntry {
            sql_table: sql_table.to_string(),
            handle_ident: export.name.clone(),
            row_struct_name: row_name,
            columns: table_columns,
        });
        globals.insert(
            export.name.clone(),
            ValType::Struct(sql_table.to_string()),
        );
    }
    Ok(())
}

/// `List<SelectRow<users>>` 注釈用: `SelectRow` + テーブルハンドル名。
pub fn resolve_select_row_type(
    di_structs: &HashMap<String, StructDecl>,
    table_handle: &str,
) -> Option<String> {
    let name = monomorph_struct_name(SELECT_ROW_STRUCT, &[table_handle.to_string()]);
    if di_structs.contains_key(&name) {
        Some(name)
    } else {
        None
    }
}

#[allow(dead_code)]
pub fn program_has_pg_table_exports(program: &crate::ast::Program) -> bool {
    !program.module_exports.is_empty()
        || program.items.iter().any(|i| matches!(i, TopLevel::Struct(_)))
}