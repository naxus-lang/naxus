//! One set of method names for semantic analysis and LLVM lowering.
use super::types::{MethodTypes, ValType, infer_expr, register_error};
use crate::{Diagnostic, ast::Expr};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StringMethod {
    Length,
    ByteLength,
    CharAt,
    CodePointAt,
    ByteOffset,
    ScalarIndex,
    Substring,
    IndexOf,
    Contains,
    StartsWith,
    EndsWith,
}

impl StringMethod {
    pub fn named(name: &str) -> Option<Self> {
        Some(match name {
            "length" => Self::Length,
            "byteLength" => Self::ByteLength,
            "charAt" => Self::CharAt,
            "codePointAt" => Self::CodePointAt,
            "byteOffset" => Self::ByteOffset,
            "scalarIndex" => Self::ScalarIndex,
            "substring" => Self::Substring,
            "indexOf" => Self::IndexOf,
            "contains" => Self::Contains,
            "startsWith" => Self::StartsWith,
            "endsWith" => Self::EndsWith,
            _ => return None,
        })
    }

    pub(super) fn check(
        self,
        ctx: &mut MethodTypes<'_>,
        recv: &Expr,
        name: &str,
        args: &[Expr],
        at: &str,
    ) -> Result<ValType, Diagnostic> {
        use StringMethod::*;
        let (expected, result): (&[ValType], ValType) = match self {
            Length | ByteLength => (&[], ValType::Int),
            CharAt => (&[ValType::Int], ValType::String),
            CodePointAt | ByteOffset | ScalarIndex => (&[ValType::Int], ValType::Int),
            Substring => (&[ValType::Int, ValType::Int], ValType::String),
            IndexOf => (&[ValType::String], ValType::Int),
            Contains | StartsWith | EndsWith => (&[ValType::String], ValType::Bool),
        };
        if expected.len() != args.len() {
            return Err(Diagnostic::new(format!(
                "string.{name} の引数は {} 個です",
                expected.len()
            )));
        }
        for (i, (arg, ty)) in args.iter().zip(expected).enumerate() {
            if infer_expr(ctx, arg, at)? != *ty {
                return Err(Diagnostic::new(format!(
                    "string.{name} の第 {} 引数には {} が必要です",
                    i + 1,
                    super::types::format_val_type(ty)
                )));
            }
        }
        if self == Substring {
            let start = ctx.extents.position(&args[0]);
            let end = ctx.extents.position(&args[1]);
            let limit = match recv {
                Expr::String(s) => Some(s.chars().count() as i64),
                _ => None,
            };
            for pos in [start, end].into_iter().flatten() {
                if pos < 0 || limit.is_some_and(|len| pos > len) {
                    return Err(Diagnostic::new(format!(
                        "substring の位置 {pos} は範囲外です"
                    )));
                }
            }
            if matches!((start, end), (Some(a), Some(b)) if a > b) {
                return Err(Diagnostic::new(
                    "substring の開始位置は終了位置以下にしてください",
                ));
            }
            register_error(ctx, "BoundsError", "@naxus/collections/bounds-error")?;
        }
        Ok(result)
    }
}
