//! Decimal operations preserve all base-ten digits. Modes are only recognized
//! in the mode argument, so user methods named round/divide remain available.
use super::types::{MethodTypes, ValType, infer_expr};
use crate::{
    ast::{Expr, StructDecl, StructField},
    diagnostic::Diagnostic,
};

// Literals and the syntax crate's JSON decoder use the same canonical
// spelling as the runtime. No limit on significant digits or scale.
pub(crate) fn canonical(text: &str) -> Option<String> {
    let unsigned = text.strip_prefix(['+', '-']).unwrap_or(text);
    let (whole, frac) = match unsigned.split_once('.') {
        Some((_, "")) => return None,
        Some(parts) => parts,
        None => (unsigned, ""),
    };
    if whole.is_empty()
        || !whole
            .bytes()
            .chain(frac.bytes())
            .all(|c| c.is_ascii_digit())
    {
        return None;
    }
    let whole = whole.trim_start_matches('0');
    let frac = frac.trim_end_matches('0');
    let mut result = String::new();
    if text.starts_with('-') && !(whole.is_empty() && frac.is_empty()) {
        result.push('-');
    }
    result.push_str(if whole.is_empty() { "0" } else { whole });
    if !frac.is_empty() {
        result.push('.');
        result.push_str(frac);
    }
    Some(result)
}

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

// Supply the payload even when the caller has no typed interceptor.
// An imported declaration must agree with the runtime layout.
pub(super) fn register_error(ctx: &mut MethodTypes<'_>) -> Result<(), Diagnostic> {
    let name = "DecimalError";
    if let Some(decl) = ctx.di.structs.get(name) {
        if !decl.type_params.is_empty()
            || !matches!(decl.fields.as_slice(),[f] if f.name=="code" && f.type_name=="int" && !f.nullable && f.type_args.is_empty())
        {
            return Err(Diagnostic::new(
                "DecimalError には stdlib/math/decimal-error を使用してください",
            ));
        }
    }
    ctx.extra_structs
        .entry(name.into())
        .or_insert_with(|| StructDecl {
            name: name.into(),
            decorators: vec![],
            type_params: vec![],
            fields: vec![StructField {
                name: "code".into(),
                type_name: "int".into(),
                type_args: vec![],
                nullable: false,
            }],
        });
    Ok(())
}
