//! 組み込み `Tuple<T0, T1, …>` の単態化（フィールド `_0`, `_1`, …）。

use std::collections::HashMap;

use crate::ast::{StructDecl, StructField};
use crate::diagnostic::Diagnostic;
use crate::sem::generics::monomorph_struct_name;

pub const TUPLE_BUILTIN: &str = "Tuple";

pub fn tuple_field_name(index: usize) -> String {
    format!("_{index}")
}

/// `["int", "string"]` → `Tuple_int_string`
pub fn tuple_monomorph_name(type_args: &[String]) -> String {
    monomorph_struct_name(TUPLE_BUILTIN, type_args)
}

pub fn tuple_monomorph_decl(type_args: &[String]) -> Result<StructDecl, Diagnostic> {
    if type_args.len() < 2 {
        return Err(Diagnostic::new(
            "Tuple の型引数は 2 個以上必要です".to_string(),
        ));
    }
    let fields = type_args
        .iter()
        .enumerate()
        .map(|(i, ty)| StructField {
            name: tuple_field_name(i),
            nullable: false,
            type_name: ty.clone(),
            type_args: Vec::new(),
        })
        .collect();
    Ok(StructDecl {
        is_view: false,
        variants: Vec::new(),
        application: None,
        decorators: vec![],
        name: tuple_monomorph_name(type_args),
        type_params: vec![],
        fields,
    })
}

/// 式の型からタプル型引数文字列を得る。
pub fn tuple_type_name_for_val(ty: &crate::sem::types::ValType) -> Result<String, Diagnostic> {
    use crate::sem::types::ValType;
    match ty {
        ValType::Double => Ok("double".to_string()),
        ValType::Number(n) => Ok(n.name().into()),
        ValType::Int => Ok("int".to_string()),
        ValType::Bool => Ok("boolean".to_string()),
        ValType::Decimal => Ok("decimal".into()),
        ValType::String => Ok("string".to_string()),
        ValType::Struct(name) => Ok(name.clone()),
        _ => Err(Diagnostic::new(format!(
            "タプル要素に使えない型です（{:?}）",
            ty
        ))),
    }
}

pub fn ensure_tuple_monomorph(
    map: &mut HashMap<String, StructDecl>,
    type_args: &[String],
) -> Result<String, Diagnostic> {
    let name = tuple_monomorph_name(type_args);
    if !map.contains_key(&name) {
        map.insert(name.clone(), tuple_monomorph_decl(type_args)?);
    }
    Ok(name)
}
