//! Decimal operations preserve all base-ten digits. Modes are only recognized
//! in the mode argument, so user methods named round/divide remain available.
use super::types::{MethodTypes, ValType, infer_expr};
use crate::{ast::Expr, diagnostic::Diagnostic};

pub fn rounding_mode(expr: &Expr) -> Option<i32> {
    let Expr::Field { object, field } = expr else {
        return None;
    };
    if !matches!(object.as_ref(),Expr::Variable{name,..} if name=="RoundingMode") {
        return None;
    }
    Some(match field.as_str() {
        "HalfUp" => 1,
        "HalfEven" => 2,
        "Down" => 3,
        "Up" => 4,
        "Floor" => 5,
        "Ceiling" => 6,
        "HalfDown" => 7,
        _ => return None,
    })
}

pub(super) fn method(
    ctx: &mut MethodTypes<'_>,
    method: &str,
    args: &[Expr],
    at: &str,
) -> Result<ValType, Diagnostic> {
    let (scale, mode) = match (method, args) {
        ("round", [s, m]) => (s, m),
        ("divide", [rhs, s, m]) if infer_expr(ctx, rhs, at)? == ValType::Decimal => (s, m),
        _ => {
            return Err(Diagnostic::new(format!(
                "{at}: decimal.round(桁数, 丸め方法) または decimal.divide(decimal, 桁数, 丸め方法) を指定してください"
            )));
        }
    };
    if infer_expr(ctx, scale, at)? != ValType::Int || matches!(scale,Expr::Int(n) if *n<0) {
        return Err(Diagnostic::new(format!(
            "{at}: 小数点以下の桁数は 0 以上の int です"
        )));
    }
    if rounding_mode(mode).is_none() {
        return Err(Diagnostic::new(format!(
            "{at}: RoundingMode.HalfUp などの丸め方法を指定してください"
        )));
    }
    register_error(ctx)?;
    Ok(ValType::Decimal)
}

pub(super) fn register_error(ctx: &mut MethodTypes<'_>) -> Result<(), Diagnostic> {
    super::types::register_error(ctx, "DecimalError", "@naxus/math/decimal-error")
}
