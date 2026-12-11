//! struct 型パラメータの単態化（路線 A 土台）。

use std::collections::HashMap;

use crate::ast::{StructDecl, StructField};
use crate::diagnostic::Diagnostic;

/// `Box` + `["Point"]` → `Box_Point`
pub fn monomorph_struct_name(base: &str, type_args: &[String]) -> String {
    if type_args.is_empty() {
        return base.to_string();
    }
    let suffix: Vec<&str> = type_args.iter().map(String::as_str).collect();
    format!("{}_{}", base, suffix.join("_"))
}

pub fn substitute_type_ref(
    type_name: &str,
    type_params: &[String],
    type_args: &[String],
) -> Result<String, Diagnostic> {
    if let Some(i) = type_params.iter().position(|p| p == type_name) {
        return Ok(type_args
            .get(i)
            .cloned()
            .ok_or_else(|| Diagnostic::new("内部エラー: 型引数の数が不足しています".to_string()))?);
    }
    Ok(type_name.to_string())
}

/// ジェネリック struct 宣言を具体型で展開した `StructDecl`（合成名）。
pub fn monomorph_struct_decl(
    decl: &StructDecl,
    type_args: &[String],
) -> Result<StructDecl, Diagnostic> {
    if decl.type_params.is_empty() {
        return Err(Diagnostic::new(format!(
            "struct `{}` は型パラメータを持ちません",
            decl.name
        )));
    }
    if type_args.len() != decl.type_params.len() {
        return Err(Diagnostic::new(format!(
            "struct `{}` の型引数は {} 個必要です（いま: {} 個）",
            decl.name,
            decl.type_params.len(),
            type_args.len()
        )));
    }
    for arg in type_args {
        if decl.type_params.contains(arg) {
            return Err(Diagnostic::new(format!(
                "型引数に型パラメータ `{arg}` を渡せません"
            )));
        }
    }
    let mut fields = Vec::with_capacity(decl.fields.len());
    for f in &decl.fields {
        if f.type_args.is_empty() {
            let type_name = substitute_type_ref(&f.type_name, &decl.type_params, type_args)?;
            fields.push(StructField {
                name: f.name.clone(),
                nullable: f.nullable,
                type_name,
                type_args: Vec::new(),
            });
        } else if f.type_name == crate::sem::builtin::LIST_BUILTIN && f.type_args.len() == 1 {
            let elem = substitute_type_ref(&f.type_args[0], &decl.type_params, type_args)?;
            fields.push(StructField {
                name: f.name.clone(),
                nullable: f.nullable,
                type_name: crate::sem::builtin::LIST_BUILTIN.to_string(),
                type_args: vec![elem],
            });
        } else if f.type_name == crate::sem::builtin::MAP_BUILTIN {
            return Err(Diagnostic::new(
                "ジェネリック struct の Map フィールドは MVP 未対応です".to_string(),
            ));
        } else {
            return Err(Diagnostic::new(format!(
                "ジェネリック struct のフィールド型 `{}` は MVP 未対応です",
                f.type_name
            )));
        }
    }
    Ok(StructDecl {
        decorators: Vec::new(),
        name: monomorph_struct_name(&decl.name, type_args),
        type_params: Vec::new(),
        fields,
    })
}

pub fn ensure_monomorph_in_map(
    map: &mut HashMap<String, StructDecl>,
    decl: &StructDecl,
    type_args: &[String],
) -> Result<String, Diagnostic> {
    let name = monomorph_struct_name(&decl.name, type_args);
    if !map.contains_key(&name) && !decl.type_params.is_empty() {
        map.insert(name.clone(), monomorph_struct_decl(decl, type_args)?);
    }
    Ok(name)
}