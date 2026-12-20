use super::{Diagnostic, Expr, MethodTypes, ValType, err, infer_expr, nullable_inner};

pub(super) fn infer_binary(
    ctx: &mut MethodTypes<'_>,
    op: &str,
    left: &Expr,
    right: &Expr,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if matches!(op, "==" | "!=") {
        if matches!(right, Expr::Null) {
            let lt = infer_expr(ctx, left, where_at)?;
            if matches!(lt, ValType::Ptr(_))
                || lt == ValType::Native
                || nullable_inner(&lt).is_some()
            {
                return Ok(ValType::Bool);
            }
        }
        if matches!(left, Expr::Null) {
            let rt = infer_expr(ctx, right, where_at)?;
            if matches!(rt, ValType::Ptr(_))
                || rt == ValType::Native
                || nullable_inner(&rt).is_some()
            {
                return Ok(ValType::Bool);
            }
        }
    }
    let lt = infer_expr(ctx, left, where_at)?;
    let rt = infer_expr(ctx, right, where_at)?;
    if lt == ValType::Decimal && rt == lt {
        return match op {
            "==" | "!=" | "<" | ">" | "<=" | ">=" => Ok(ValType::Bool),
            "+" | "-" | "*" => Ok(lt),
            "/" => {
                crate::sem::decimal::register_error(ctx)?;
                Ok(lt)
            }
            _ => Err(err(where_at, "decimal で使える演算は四則演算と比較です")),
        };
    }
    if op == "+" && lt == ValType::String && rt == ValType::String {
        return Ok(ValType::String);
    }
    if matches!(op, "==" | "!=") && lt == ValType::String && rt == ValType::String {
        return Ok(ValType::Double);
    }
    if matches!(lt, ValType::Tag(_)) || matches!(rt, ValType::Tag(_)) {
        if lt == rt && matches!(op, "==" | "!=") {
            return Ok(ValType::Bool);
        }
        return Err(err(
            where_at,
            "enum は同じ型の値どうしで == と != のみ使えます",
        ));
    }
    if lt == ValType::Bool && rt == ValType::Bool {
        if matches!(op, "==" | "!=") {
            return Ok(ValType::Bool);
        }
        return Err(err(
            where_at,
            "boolean では == と != のみ使えます".to_string(),
        ));
    }
    if let (Some(a), Some(b)) = (lt.numeric(), rt.numeric()) {
        if matches!(op, "<<" | ">>") && !a.float() && !b.float() {
            if let Expr::Int(n) = right {
                if !(0..a.bits() as i64).contains(n) {
                    return Err(err(
                        where_at,
                        format!("{} のシフト幅は 0 以上 {} 未満です", a.name(), a.bits()),
                    ));
                }
            }
            return Ok(lt);
        }
        if a == b {
            match op {
                "==" | "!=" | "<" | ">" | "<=" | ">=" => {
                    return Ok(if lt == ValType::Double {
                        lt
                    } else {
                        ValType::Bool
                    });
                }
                "+" | "-" | "*" | "/" => return Ok(lt),
                "&" | "|" | "^" | "%" if !a.float() => return Ok(lt),
                _ => {
                    return Err(err(
                        where_at,
                        format!("{} では演算子 {op} は使えません", a.name()),
                    ));
                }
            }
        }
    }
    Err(err(
        where_at,
        format!("演算子 {op} は同型の数値 / boolean、または string の + / == / != で使えます"),
    ))
}
