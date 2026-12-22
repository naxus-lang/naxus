use super::ffi::infer_extern_call;
use super::{
    Diagnostic, Expr, MethodTypes, TypeRef, ValType, bound_scope, err, infer_expr,
    resolve_type_ref, split_angle_type,
};

pub(super) fn infer_call(
    ctx: &mut MethodTypes<'_>,
    callee: &str,
    args: &[Expr],
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    match callee {
        "#guard:pick" => {
            let first = infer_expr(ctx, &args[1], where_at)?;
            if !matches!(
                first,
                ValType::Int
                    | ValType::Double
                    | ValType::Number(_)
                    | ValType::Bool
                    | ValType::Tag(_)
                    | ValType::String
                    | ValType::Decimal
                    | ValType::Struct(_)
                    | ValType::ListInstance { .. }
                    | ValType::MapInstance { .. }
                    | ValType::Object(_)
            ) {
                return Err(err(where_at, "race は所有可能な結果型を指定してください"));
            }
            for arg in &args[2..] {
                if infer_expr(ctx, arg, where_at)? != first {
                    return Err(err(where_at, "race の結果型が一致しません"));
                }
            }
            Ok(first)
        }
        _ if callee.starts_with("#guard:") => {
            if let Some(uses) = ctx.uses.as_deref_mut() {
                uses.allocation_errors = true;
            }
            Ok(ValType::Void)
        }
        "#rx:check" => Ok(ValType::Bool),
        _ if callee.starts_with("#rx:sample:") || callee.starts_with("#rx:borrow:") => {
            let t = &callee["#rx:sample:".len()..];
            let (name, type_args) = split_angle_type(t).unwrap_or((t.to_owned(), vec![]));
            let expected = resolve_type_ref(ctx.di, &TypeRef { name, type_args })?;
            if let Some(value) = args.first() {
                if infer_expr(ctx, value, where_at)? != expected {
                    return Err(err(where_at, "Subject の通知型が一致しません"));
                }
                Ok(ValType::Void)
            } else {
                Ok(expected)
            }
        }
        _ if callee.starts_with("#rx:") => {
            let expected = match callee.rsplit(':').next() {
                Some("double") => ValType::Double,
                Some("string") => ValType::String,
                Some("boolean") => ValType::Bool,
                _ => ValType::Int,
            };
            for arg in args {
                if infer_expr(ctx, arg, where_at)? != expected {
                    return Err(err(where_at, "Subject の通知型が一致しません"));
                }
            }
            Ok(ValType::Void)
        }
        _ if callee.starts_with("#event:") => {
            if let Some(uses) = ctx.uses.as_deref_mut() {
                uses.allocation_errors = true;
            }
            let op = &callee[7..];
            for (i, arg) in args.iter().enumerate() {
                let want = if op == "27" && i == 3 {
                    ValType::ListInstance {
                        element_type: "int".into(),
                        anon_element: None,
                    }
                } else if i >= 3 {
                    ValType::String
                } else {
                    ValType::Int
                };
                if infer_expr(ctx, arg, where_at)? != want {
                    return Err(err(
                        where_at,
                        format!("非同期操作の引数 {} は {:?} が必要です", i + 1, want),
                    ));
                }
            }
            Ok(match op {
                "10" | "11" | "14" => ValType::Bool,
                "15" => ValType::String,
                "29" => ValType::ListInstance {
                    element_type: "int".into(),
                    anon_element: None,
                },
                "30" => ValType::Void,
                "9" | "12" | "16" | "17" | "18" | "19" => ValType::Void,
                _ => ValType::Int,
            })
        }
        crate::resume::LOAD | crate::resume::LANE | crate::resume::INPUT => Ok(ValType::Int),
        _ if callee.starts_with(crate::resume::PREFIX) => Ok(ValType::Void),
        _ if callee.starts_with("#parallel:") => Ok(ctx.di.parallel
            [crate::sem::parallel::id(callee)]
        .result
        .clone()),
        _ if crate::sem::references::operation(callee) => {
            crate::sem::references::infer(ctx, callee, args, where_at)
        }
        _ => {
            if callee == "#decimal" {
                return Ok(ValType::Decimal);
            }
            if callee == "decimal" {
                let [arg] = args else {
                    return Err(err(
                        where_at,
                        "decimal は整数または十進文字列 1 個を受け取ります",
                    ));
                };
                let from = infer_expr(ctx, arg, where_at)?;
                if from == ValType::String {
                    crate::sem::decimal::register_error(ctx)?;
                } else if !from.numeric().is_some_and(|n| !n.float()) {
                    return Err(err(
                        where_at,
                        "decimal への変換には整数または十進文字列を使ってください",
                    ));
                }
                return Ok(ValType::Decimal);
            }
            let cast = crate::Numeric::named(callee);
            if cast.is_some() || matches!(callee, "#not" | "#neg") {
                let [arg] = args else {
                    return Err(err(where_at, "数値変換には引数が 1 個必要です"));
                };
                let ty = infer_expr(ctx, arg, where_at)?;
                if callee == "#neg" && ty == ValType::Decimal {
                    return Ok(ty);
                }
                if matches!(callee, "CInt" | "CUInt" | "CSize") {
                    if let Some(uses) = ctx.uses.as_deref_mut() {
                        uses.allocation_errors = true
                    }
                    if ty.numeric().is_some_and(|n| n.float()) {
                        return Err(err(where_at, "C 整数への変換には整数を指定してください"));
                    }
                }
                let n = ty
                    .numeric()
                    .ok_or_else(|| err(where_at, "数値型の引数が必要です"))?;
                if callee == "#not" && n.float() {
                    return Err(err(where_at, "~ は整数型にのみ使えます"));
                }
                return Ok(cast.unwrap_or(n).ty());
            }
            if bound_scope(ctx, callee).is_some() {
                return Err(err(
                    where_at,
                    format!("スコープ引数 `{callee}` は関数ではありません"),
                ));
            }
            infer_extern_call(ctx, callee, args, where_at)
        }
    }
}
