//! Fixed-size, trivially copyable elements. A slice never owns its backing array.
use super::types::{MethodTypes, ValType, infer_expr};
use crate::{Numeric, ast::Expr, diagnostic::Diagnostic};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ArrayElement {
    Number(Numeric),
    Bool,
}
impl ArrayElement {
    pub fn width(self) -> u32 {
        match self {
            Self::Bool => 1,
            Self::Number(n) => n.bits() / 8,
        }
    }
    pub fn from_type(ty: &ValType) -> Result<Self, Diagnostic> {
        if ty == &ValType::Bool {
            return Ok(Self::Bool);
        }
        ty.numeric().map(Self::Number).ok_or_else(|| {
            Diagnostic::new("配列の要素には固定幅の数値または boolean を指定してください")
        })
    }
    fn named(name: &str) -> Result<Self, Diagnostic> {
        if name == "boolean" {
            return Ok(Self::Bool);
        }
        Numeric::named(name).map(Self::Number).ok_or_else(|| {
            Diagnostic::new(format!(
                "配列の要素には固定幅の数値または boolean を指定してください。{name} は未対応です"
            ))
        })
    }
    pub fn ty(self) -> ValType {
        match self {
            Self::Bool => ValType::Bool,
            Self::Number(n) => n.ty(),
        }
    }
    pub fn name(self) -> &'static str {
        match self {
            Self::Bool => "boolean",
            Self::Number(n) => n.name(),
        }
    }
}

// Keep enormous declarations out of both the stack frame and LLVM aggregate lowering.
fn fixed(element: ArrayElement, len: u32) -> Result<ValType, Diagnostic> {
    if len > 65536 / element.width() {
        return Err(Diagnostic::new("Array 1 個の上限は 65536 バイトです"));
    }
    Ok(ValType::Array { element, len })
}

pub fn sequence_type(name: &str, args: &[String]) -> Result<ValType, Diagnostic> {
    match (name, args) {
        ("Array", [ty, n]) => fixed(
            ArrayElement::named(ty)?,
            n.parse()
                .map_err(|_| Diagnostic::new("Array の長さは u32 の範囲で指定してください"))?,
        ),
        ("Slice", [ty]) => Ok(ValType::Slice(ArrayElement::named(ty)?)),
        _ => Err(Diagnostic::new(
            "Array<T, N> または Slice<T> を指定してください",
        )),
    }
}

pub(super) fn literal(
    ctx: &mut MethodTypes<'_>,
    items: &[Expr],
    at: &str,
) -> Result<ValType, Diagnostic> {
    let Some((first, rest)) = items.split_first() else {
        return Err(Diagnostic::new(
            "空配列は new Array<T, 0> {} で初期化してください",
        ));
    };
    let ty = infer_expr(ctx, first, at)?;
    let element = ArrayElement::from_type(&ty)?;
    for item in rest {
        if infer_expr(ctx, item, at)? != ty {
            return Err(Diagnostic::new(format!(
                "{at}: 配列リテラルの要素は同じ型にしてください"
            )));
        }
    }
    fixed(
        element,
        items
            .len()
            .try_into()
            .map_err(|_| Diagnostic::new("配列が長すぎます"))?,
    )
}

// Only immutable extents are facts. An int local may have been reassigned
// by a loop or a branch, so never substitute its initializer here.
#[derive(Clone, Default)]
pub(super) struct Extents(std::collections::HashMap<String, Option<i64>>);

impl Extents {
    pub(super) fn bind(&mut self, name: &str, ty: &ValType, init: Option<&Expr>) {
        let len = match ty {
            ValType::Ref(t) | ValType::MutRef(t) => match t.as_ref() {
                ValType::Array { len, .. } => Some(i64::from(*len)),
                _ => return,
            },
            ValType::Array { len, .. } => Some(i64::from(*len)),
            ValType::Slice(_) => init.and_then(|e| self.length(e)),
            _ => return,
        };
        self.0.insert(name.into(), len);
    }

    pub(super) fn named_sequence(&self, name: &str) -> bool {
        self.0.contains_key(name)
    }

    fn length(&self, e: &Expr) -> Option<i64> {
        match e {
            Expr::Variable { name, .. } => self.0.get(name).copied().flatten(),
            Expr::String(text) => text.chars().count().try_into().ok(),
            Expr::ArrayLit { elements } => elements.len().try_into().ok(),
            Expr::New {
                type_name,
                type_args,
                ..
            } if type_name == "Array" => type_args.get(1)?.parse().ok(),
            Expr::MethodCall { method, args, .. } if method == "slice" && args.len() == 2 => {
                let start = self.position(&args[0])?;
                let end = self.position(&args[1])?;
                end.checked_sub(start)
            }
            Expr::Ternary {
                then_expr,
                else_expr,
                ..
            } => {
                let n = self.length(then_expr)?;
                (self.length(else_expr)? == n).then_some(n)
            }
            _ => None,
        }
    }

    pub(super) fn position(&self, expr: &Expr) -> Option<i64> {
        match expr {
            Expr::Int(i) => Some(*i),
            Expr::MethodCall {
                receiver,
                method,
                args,
                ..
            } if method == "length" && args.is_empty() => self.length(receiver),
            Expr::Binary { op, left, right } => {
                let a = self.position(left)?;
                let b = self.position(right)?;
                match op.as_str() {
                    "+" => Some(a.wrapping_add(b)),
                    "-" => Some(a.wrapping_sub(b)),
                    "*" => Some(a.wrapping_mul(b)),
                    "/" => a.checked_div(b),
                    "%" => a.checked_rem(b),
                    _ => None,
                }
            }
            _ => None,
        }
    }

    fn bound(&self, ty: &ValType, e: &Expr) -> Option<i64> {
        if let ValType::Array { len, .. } = ty {
            Some(i64::from(*len))
        } else {
            self.length(e)
        }
    }
}

pub(super) fn bounds_error(ctx: &mut MethodTypes<'_>) -> Result<(), Diagnostic> {
    super::types::register_error(ctx, "BoundsError", "@naxus/collections/bounds-error")
}

pub(super) fn check_index(
    ctx: &mut MethodTypes<'_>,
    ty: &ValType,
    object: &Expr,
    index: &Expr,
) -> Result<(), Diagnostic> {
    if let Some(i) = ctx.extents.position(index) {
        if i < 0 || ctx.extents.bound(ty, object).is_some_and(|len| i >= len) {
            return Err(Diagnostic::new(format!("配列の添字 {i} は範囲外です")));
        }
    }
    bounds_error(ctx)
}

pub(super) fn method(
    ctx: &mut MethodTypes<'_>,
    ty: &ValType,
    receiver: &Expr,
    method: &str,
    args: &[Expr],
    at: &str,
) -> Result<ValType, Diagnostic> {
    let element = match ty {
        ValType::Array { element, .. } | ValType::Slice(element) => *element,
        _ => unreachable!(),
    };
    match (method, args) {
        ("length", []) => Ok(ValType::Int),
        ("slice", [start, end]) => {
            let limit = ctx.extents.bound(ty, receiver);
            for arg in args {
                if infer_expr(ctx, arg, at)? != ValType::Int {
                    return Err(Diagnostic::new(
                        "slice の開始位置と終了位置は int で指定してください",
                    ));
                }
                if let Some(i) = ctx.extents.position(arg) {
                    if i < 0 || limit.is_some_and(|n| i > n) {
                        return Err(Diagnostic::new(format!("slice の位置 {i} は範囲外です")));
                    }
                }
            }
            let positions = (ctx.extents.position(start), ctx.extents.position(end));
            if matches!(positions, (Some(a), Some(b)) if a > b) {
                return Err(Diagnostic::new(
                    "slice の開始位置は終了位置以下にしてください",
                ));
            }
            bounds_error(ctx)?;
            Ok(ValType::Slice(element))
        }
        _ => Err(Diagnostic::new(
            "配列には length() または slice(start, end) を使ってください",
        )),
    }
}
