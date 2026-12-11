//! select 投影用の合成 struct と匿名行型。

use std::collections::HashMap;

use crate::ast::{StructDecl, StructField};
use crate::sem::pg_catalog::TableCatalogEntry;
use crate::sem::types::{primitive_name_to_val, ValType};

pub fn projection_struct_name(row_struct: &str, columns: &[String]) -> String {
    let mut cols = columns.to_vec();
    cols.sort();
    format!("{}_sel_{}", row_struct, cols.join("_"))
}

pub fn ensure_projection_struct(
    extra_structs: &mut HashMap<String, StructDecl>,
    row_structs: &HashMap<String, StructDecl>,
    catalog: &[TableCatalogEntry],
    row_struct: &str,
    columns: &[String],
) -> Result<String, String> {
    let entry = catalog
        .iter()
        .find(|e| e.row_struct_name == row_struct)
        .ok_or_else(|| format!("内部エラー: 行 struct `{row_struct}` が catalog にありません"))?;
    let row = row_structs
        .get(row_struct)
        .ok_or_else(|| format!("struct `{row_struct}` がありません"))?;
    let name = if columns.len() == entry.columns.len()
        && columns
            .iter()
            .all(|c| entry.columns.iter().any(|col| col.name == *c))
    {
        row_struct.to_string()
    } else {
        projection_struct_name(row_struct, columns)
    };
    if extra_structs.contains_key(&name) || row_structs.contains_key(&name) {
        return Ok(name);
    }
    let mut fields = Vec::new();
    for col_name in columns {
        let src = row
            .fields
            .iter()
            .find(|f| f.name == *col_name)
            .ok_or_else(|| format!("列 `{col_name}` が `{row_struct}` にありません"))?;
        fields.push(StructField {
            name: src.name.clone(),
            nullable: src.nullable,
            type_name: src.type_name.clone(),
            type_args: src.type_args.clone(),
        });
    }
    extra_structs.insert(
        name.clone(),
        StructDecl {
            decorators: vec![],
            name: name.clone(),
            type_params: vec![],
            fields,
        },
    );
    Ok(name)
}

pub fn anon_row_type_from_struct_name(
    extra_structs: &HashMap<String, StructDecl>,
    row_structs: &HashMap<String, StructDecl>,
    struct_name: &str,
) -> Result<ValType, String> {
    let decl = extra_structs
        .get(struct_name)
        .or_else(|| row_structs.get(struct_name))
        .ok_or_else(|| format!("内部エラー: 投影 struct `{struct_name}` がありません"))?;
    let mut fields = Vec::new();
    for f in &decl.fields {
        let inner = field_to_val_type(f)?;
        let ty = if f.nullable {
            ValType::Nullable(Box::new(inner))
        } else {
            inner
        };
        fields.push((f.name.clone(), ty));
    }
    Ok(ValType::AnonStruct(fields))
}

fn field_to_val_type(field: &StructField) -> Result<ValType, String> {
    if let Some(p) = primitive_name_to_val(&field.type_name) {
        if p != ValType::Native {
            return Ok(p);
        }
    }
    if field.type_args.is_empty() {
        return Ok(ValType::Struct(field.type_name.clone()));
    }
    Err(format!(
        "投影行の匿名型: フィールド `{}` の型 `{}` は未対応です",
        field.name, field.type_name
    ))
}