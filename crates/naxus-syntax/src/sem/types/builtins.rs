use super::{
    Diagnostic, Expr, MethodTypes, ValType, infer_expr, json_list_element, primitive_name_to_val,
    span_diag,
};

pub(super) fn infer_json_decode(
    ctx: &mut MethodTypes<'_>,
    type_args: &[String],
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if type_args.len() != 1 {
        return Err(span_diag(
            span,
            "Json.decode は型引数 1 個です。例: Json.decode<User>(text) / Json.decode<List<User>>(text)",
        ));
    }
    let st = &type_args[0];
    let result = if ctx.di.structs.contains_key(st) {
        ValType::Struct(st.clone())
    } else if let Some(element) = json_list_element(st) {
        if !ctx.di.structs.contains_key(&element) {
            return Err(span_diag(
                span,
                format!("Json.decode の List 要素 `{element}` は struct である必要があります"),
            ));
        }
        ValType::ListInstance {
            element_type: element,
            anon_element: None,
        }
    } else {
        return Err(span_diag(
            span,
            format!("Json.decode の型引数 `{st}` は struct か List<struct> である必要があります"),
        ));
    };
    if args.len() != 1 {
        return Err(span_diag(span, "Json.decode は JSON 文字列 1 引数です"));
    }
    if infer_expr(ctx, &args[0], where_at)? != ValType::String {
        return Err(span_diag(
            span,
            "Json.decode の引数は string（例: req.body）です",
        ));
    }
    // The JSON runtime only supports the original numeric wire types.
    // Inspect nested fields too, before generating an incompatible decoder.
    let root = json_list_element(st).unwrap_or_else(|| st.clone());
    let mut todo = vec![root.as_str()];
    let mut seen = std::collections::HashSet::new();
    while let Some(name) = todo.pop() {
        if !seen.insert(name) {
            continue;
        }
        let Some(decl) = ctx.di.structs.get(name) else {
            continue;
        };
        if decl.is_enum() {
            return Err(span_diag(span, "Json.decode の enum は未対応です"));
        }
        for field in &decl.fields {
            let ty = field.type_args.last().unwrap_or(&field.type_name);
            if field.type_name == "Array" {
                return Err(span_diag(
                    span,
                    "Json.decode の Array フィールドは未対応です",
                ));
            }
            if matches!(primitive_name_to_val(ty), Some(ValType::Number(_))) {
                return Err(span_diag(
                    span,
                    format!(
                        "Json.decode は {name}.{} の {ty} に未対応です。int または double に読み込んでから明示変換してください",
                        field.name
                    ),
                ));
            }
            todo.push(ty);
        }
    }
    Ok(result)
}

pub(super) fn infer_pg_connection_open(
    ctx: &mut MethodTypes<'_>,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if args.len() != 1 {
        return Err(span_diag(
            span,
            "PgConnection.open は conninfo 文字列 1 引数です",
        ));
    }
    if infer_expr(ctx, &args[0], where_at)? != ValType::String {
        return Err(span_diag(span, "PgConnection.open の引数は string です"));
    }
    Ok(ValType::PgConnectionInstance)
}

pub(super) fn infer_pg_connection_instance_method(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    match method {
        "scalar" => {
            if args.len() != 1 {
                return Err(span_diag(
                    span,
                    "PgConnection.scalar は SQL 文字列 1 引数です",
                ));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "PgConnection.scalar の引数は string です"));
            }
            Ok(ValType::Double)
        }
        "close" => {
            if !args.is_empty() {
                return Err(span_diag(span, "PgConnection.close に引数は付けられません"));
            }
            Ok(ValType::Double)
        }
        _ => Err(span_diag(
            span,
            format!("PgConnection ではメソッド {method} は使えません（scalar / close のみ）"),
        )),
    }
}

pub(super) fn infer_kv_builtin(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    match method {
        "set" => {
            if args.len() != 2 {
                return Err(span_diag(
                    span,
                    "Kv.set はキーと値の 2 引数です（いずれも string）",
                ));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Kv.set の第1引数は string です"));
            }
            if infer_expr(ctx, &args[1], where_at)? != ValType::String {
                return Err(span_diag(span, "Kv.set の第2引数は string です"));
            }
            Ok(ValType::Double)
        }
        "get" => {
            if args.len() != 1 {
                return Err(span_diag(span, "Kv.get はキー 1 引数です（string）"));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Kv.get の引数は string です"));
            }
            Ok(ValType::String)
        }
        "del" => {
            if args.len() != 1 {
                return Err(span_diag(span, "Kv.del はキー 1 引数です（string）"));
            }
            if infer_expr(ctx, &args[0], where_at)? != ValType::String {
                return Err(span_diag(span, "Kv.del の引数は string です"));
            }
            Ok(ValType::Double)
        }
        _ => Err(span_diag(
            span,
            format!(
                "Kv.{method} は未対応です。組み込みは Kv.set / Kv.get / Kv.del のみです（import 不要）"
            ),
        )),
    }
}
