//! The order in the declaration determines the internal tag, never arm order.
use super::types::{MethodTypes, ValType, format_val_type, infer_expr, primitive_name_to_val};
use crate::{
    Diagnostic,
    ast::{Expr, MatchArm},
    di::ResolvedDi,
};
use std::collections::HashSet;

pub(super) fn named(di: &ResolvedDi, name: &str) -> ValType {
    if di.structs.get(name).is_some_and(|s| s.tag_only()) {
        ValType::Tag(name.into())
    } else {
        ValType::Struct(name.into())
    }
}

fn payload(name: &str) -> ValType {
    primitive_name_to_val(name).unwrap_or_else(|| ValType::Struct(name.to_owned()))
}

pub(super) fn construct(
    ctx: &mut MethodTypes<'_>,
    name: &str,
    variant: &str,
    args: Option<&[Expr]>,
    at: &str,
) -> Result<ValType, Diagnostic> {
    let v = ctx
        .di
        .structs
        .get(name)
        .and_then(|decl| decl.variants.iter().find(|v| v.name == variant))
        .ok_or_else(|| Diagnostic::new(format!("enum {name} に選択肢 .{variant} はありません")))?;
    match (&v.payload, args) {
        (None, None) => {}
        (Some(expected), Some([arg])) => {
            let ty = infer_expr(ctx, arg, at)?;
            if ty != payload(expected) {
                return Err(Diagnostic::new(format!(
                    "{name}.{variant} は {expected} を受け取ります（実際 {}）",
                    format_val_type(&ty)
                )));
            }
        }
        (None, Some(_)) => {
            return Err(Diagnostic::new(format!(
                "{name}.{variant} は値を持ちません。括弧を外してください"
            )));
        }
        (Some(t), _) => {
            return Err(Diagnostic::new(format!(
                "{name}.{variant} には {t} の値が 1 個必要です"
            )));
        }
    }
    Ok(named(ctx.di, name))
}

type Binding = Option<(String, ValType)>;
pub(super) fn patterns(
    di: &ResolvedDi,
    ty: &ValType,
    arms: &[MatchArm],
) -> Result<Vec<Binding>, Diagnostic> {
    let decl = match ty {
        ValType::Tag(name) | ValType::Struct(name) => di.structs.get(name).filter(|d| d.is_enum()),
        _ => None,
    }
    .ok_or_else(|| Diagnostic::new("match の対象は enum にしてください"))?;
    let mut bindings = Vec::with_capacity(arms.len());
    let mut seen = HashSet::new();
    for arm in arms {
        let label = &arm.variant;
        let error =
            |msg: &str| Diagnostic::new(format!("{}.{label} {msg}", decl.name)).at(arm.span);
        let Some(v) = decl.variants.iter().find(|v| v.name == *label) else {
            return Err(error("は未知の選択肢です"));
        };
        if !seen.insert(label) {
            return Err(error("が重複しています"));
        }
        bindings.push(match (&v.payload, &arm.binding) {
            (None, None) => None,
            (Some(_), Some(n)) if n == "_" => None,
            (Some(t), Some(n)) => Some((n.clone(), payload(t))),
            (Some(_), None) => return Err(error("には束縛名または _ が必要です")),
            (None, Some(_)) => return Err(error("は値を持ちません")),
        });
    }
    let missing = decl
        .variants
        .iter()
        .filter(|v| !seen.contains(&v.name))
        .map(|v| format!(".{}", v.name))
        .collect::<Vec<_>>();
    if !missing.is_empty() {
        return Err(Diagnostic::new(format!(
            "{} の match に {} が不足しています",
            decl.name,
            missing.join(", ")
        )));
    }
    Ok(bindings)
}
