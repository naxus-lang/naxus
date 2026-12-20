use super::construct::{check_struct_literal, lookup_struct_decl};
use super::fields::json_collection_element_allowed;
use super::{
    Diagnostic, Expr, MethodTypes, PRIMITIVE_STRING, ValType, err, infer_expr,
    primitive_name_to_val, span_diag,
};

pub(super) fn infer_new_map(
    ctx: &mut MethodTypes<'_>,
    _type_name: &str,
    type_args: &[String],
    entries: &[(Expr, Expr)],
    struct_fields: &[(String, Expr)],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if !struct_fields.is_empty() {
        return Err(span_diag(
            span,
            "Map の初期化は `(key, value)` のタプル列です（struct フィールド構文ではありません）",
        ));
    }
    if type_args.len() != 2 {
        return Err(span_diag(
            span,
            "組み込み Map は型引数が 2 個必要です（例: `new Map<string, Point> { … }`）",
        ));
    }
    let key_type = &type_args[0];
    let value_type = &type_args[1];
    if key_type != PRIMITIVE_STRING {
        return Err(span_diag(
            span,
            format!("Map のキー型は `string` のみです（いま: {key_type}）"),
        ));
    }
    if !json_collection_element_allowed(ctx.di, value_type) {
        return Err(span_diag(
            span,
            format!(
                "Map の値型 `{value_type}` が見つかりません（数値 / boolean / string / struct）"
            ),
        ));
    }
    for (key, value) in entries {
        let kt = infer_expr(ctx, key, where_at)?;
        if kt != ValType::String {
            return Err(span_diag(span, "Map 初期化のキーは string です"));
        }
        infer_map_value_expr(ctx, value_type, value, where_at)?;
    }
    Ok(ValType::MapInstance {
        key_type: key_type.clone(),
        value_type: value_type.clone(),
    })
}

fn infer_map_value_expr(
    ctx: &mut MethodTypes<'_>,
    value_type: &str,
    expr: &Expr,
    where_at: &str,
) -> Result<(), Diagnostic> {
    if let Some(expected) = primitive_name_to_val(value_type) {
        if infer_expr(ctx, expr, where_at)? != expected {
            return Err(err(
                where_at,
                format!("Map<string, {value_type}> の値は {value_type} です"),
            ));
        }
        return Ok(());
    }
    match expr {
        Expr::New {
            type_name,
            struct_fields,
            entries,
            type_args,
            field_map: None,
            ..
        } if entries.is_empty() && type_args.is_empty() => {
            if type_name != value_type {
                return Err(err(
                    where_at,
                    format!("Map の値型は {value_type} です（いま: {type_name}）"),
                ));
            }
            check_struct_literal(ctx, type_name, struct_fields, where_at)?;
            Ok(())
        }
        Expr::AnonStructLit { fields } => {
            check_struct_literal(ctx, value_type, fields, where_at)?;
            Ok(())
        }
        _ => {
            if infer_expr(ctx, expr, where_at)? != ValType::Struct(value_type.to_string()) {
                return Err(err(
                    where_at,
                    format!(
                        "Map<string, {value_type}> の値は `new {value_type} {{ … }}` または `{{ x: …, y: … }}` です"
                    ),
                ));
            }
            Ok(())
        }
    }
}

pub(crate) fn list_element_type_name(ty: &ValType) -> Option<String> {
    match ty {
        ValType::ListInstance { element_type, .. } => Some(element_type.clone()),
        ValType::Nullable(inner) => list_element_type_name(inner.as_ref()),
        _ => None,
    }
}

pub(crate) fn map_value_type_name(ty: &ValType) -> Option<String> {
    match ty {
        ValType::MapInstance { value_type, .. } => Some(value_type.clone()),
        ValType::Nullable(inner) => map_value_type_name(inner.as_ref()),
        _ => None,
    }
}

fn collection_element_type(
    ctx: &MethodTypes<'_>,
    element_type: &str,
) -> Result<ValType, Diagnostic> {
    if let Some(v) = primitive_name_to_val(element_type) {
        if matches!(
            v,
            ValType::Double
                | ValType::Int
                | ValType::Number(_)
                | ValType::Bool
                | ValType::String
                | ValType::Decimal
        ) {
            return Ok(v);
        }
    }
    if lookup_struct_decl(ctx, element_type).is_some() {
        return Ok(ValType::Struct(element_type.to_string()));
    }
    if crate::sem::object::runtime_object(ctx.di, element_type).is_some() {
        return Err(Diagnostic::new(format!(
            "コレクションの要素に object `{element_type}` は置けません"
        )));
    }
    Err(Diagnostic::new(format!(
        "コレクションの要素型 `{element_type}` は未対応です（数値 / boolean / string / struct）"
    )))
}

pub(super) fn infer_index(
    ctx: &mut MethodTypes<'_>,
    object: &Expr,
    index: &Expr,
    write: bool,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    let ot = match infer_expr(ctx, object, where_at)? {
        ValType::Ref(t) if !write => *t,
        ValType::MutRef(t) if !write || matches!(*t, ValType::Array { .. }) => *t,
        ValType::Nullable(inner)
            if matches!(
                inner.as_ref(),
                ValType::ListInstance { .. } | ValType::MapInstance { .. }
            ) =>
        {
            *inner
        }
        other => other,
    };
    let it = infer_expr(ctx, index, where_at)?;
    match ot {
        ValType::Slice(_) if write => return Err(err(where_at, "Slice は読み取り専用です")),
        ValType::Array { .. }
            if write
                && !matches!(object, Expr::Variable { name, .. } if ctx.locals.contains_key(name)||matches!(ctx.params.get(name),Some(ValType::MutRef(_)))) =>
        {
            return Err(err(
                where_at,
                "書き込めるのはローカルの Array だけです。引数は読み取り専用です",
            ));
        }
        ValType::Array { element, .. } | ValType::Slice(element) => {
            if it != ValType::Int {
                return Err(err(where_at, "配列の添字は int です"));
            }
            crate::sem::array::check_index(ctx, &ot, object, index)?;
            Ok(element.ty())
        }
        ValType::ListInstance { element_type, .. } => {
            if it != ValType::Int {
                return Err(err(where_at, "List の添字は int である必要があります"));
            }
            collection_element_type(ctx, &element_type).map_err(|d| err(where_at, d.message))
        }
        ValType::MapInstance { value_type, .. } => {
            if it != ValType::String {
                return Err(err(where_at, "Map の添字は string である必要があります"));
            }
            collection_element_type(ctx, &value_type).map_err(|d| err(where_at, d.message))
        }
        _ => Err(err(
            where_at,
            "添字 `[]` は Array、Slice、List、Map で使えます",
        )),
    }
}

pub(super) fn infer_list_instance_method(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
    element_type: &str,
) -> Result<ValType, Diagnostic> {
    let element =
        collection_element_type(ctx, element_type).map_err(|d| span_diag(span, d.message))?;
    let arity = match method {
        "length" | "pop" => 0,
        "add" | "remove" | "at" | "reserve" => 1,
        _ => {
            return Err(span_diag(
                span,
                format!(
                    "List にメソッド {method} がありません（length / add / remove / pop / at / reserve）"
                ),
            ));
        }
    };
    if args.len() != arity {
        return Err(span_diag(
            span,
            format!(
                "引数の個数が合いません: {method} は {arity} 個（いま: {}）",
                args.len()
            ),
        ));
    }
    match method {
        "length" => Ok(ValType::Int),
        "pop" => Ok(element),
        "reserve" => {
            if let Some(uses) = ctx.uses.as_deref_mut() {
                uses.allocation_errors = true;
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::Int {
                return Err(span_diag(span, "reserve の容量は int です"));
            }
            Ok(ValType::Void)
        }
        "add" => {
            let got = infer_expr(ctx, &args[0], where_at)?;
            if got != element {
                return Err(span_diag(span, "add の引数の型が要素型と一致しません"));
            }
            Ok(ValType::Void)
        }
        "remove" => {
            let got = infer_expr(ctx, &args[0], where_at)?;
            if got != element {
                return Err(span_diag(span, "remove の引数の型が要素型と一致しません"));
            }
            Ok(ValType::Bool)
        }
        "at" => {
            if infer_expr(ctx, &args[0], where_at)? != ValType::Int {
                return Err(span_diag(span, "at の引数は int です"));
            }
            Ok(ValType::Nullable(Box::new(element)))
        }
        _ => unreachable!(),
    }
}

pub(super) fn infer_map_instance_method(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
    value_type: &str,
) -> Result<ValType, Diagnostic> {
    let value = collection_element_type(ctx, value_type).map_err(|d| span_diag(span, d.message))?;
    let arity = match method {
        "size" => 0,
        "get" | "has" | "delete" => 1,
        "set" => 2,
        _ => {
            return Err(span_diag(
                span,
                format!("Map にメソッド {method} がありません（size / set / get / has / delete）"),
            ));
        }
    };
    if args.len() != arity {
        return Err(span_diag(
            span,
            format!(
                "引数の個数が合いません: {method} は {arity} 個（いま: {}）",
                args.len()
            ),
        ));
    }
    match method {
        "size" => Ok(ValType::Int),
        "has" => {
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Map のキーは string です"));
            }
            Ok(ValType::Bool)
        }
        "get" | "delete" => {
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Map のキーは string です"));
            }
            Ok(ValType::Nullable(Box::new(value)))
        }
        "set" => {
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Map のキーは string です"));
            }
            let got = infer_expr(ctx, &args[1], where_at)?;
            if got != value {
                return Err(span_diag(span, "set の値の型が Map の値型と一致しません"));
            }
            Ok(ValType::Void)
        }
        _ => unreachable!(),
    }
}
