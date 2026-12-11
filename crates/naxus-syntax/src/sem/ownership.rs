//! 所有権・ムーブの静的チェック（MVP）。

use std::collections::{HashMap, HashSet};

use crate::ast::{ClassDecl, Expr};
use crate::di::ResolvedDi;
use crate::diagnostic::Diagnostic;
use crate::sem::types::{infer_expr, MethodTypes, ValType};

pub struct OwnershipCtx<'a> {
    pub class: &'a ClassDecl,
    pub di: &'a ResolvedDi,
    pub params: &'a HashSet<String>,
    pub locals: &'a HashSet<String>,
    pub local_types: &'a HashMap<String, ValType>,
    pub param_types: &'a HashMap<String, ValType>,
    pub projection_structs: &'a mut std::collections::HashMap<String, crate::ast::StructDecl>,
}

impl OwnershipCtx<'_> {
    pub(crate) fn types_ctx(&mut self) -> MethodTypes<'_> {
        MethodTypes {
            class: self.class,
            di: self.di,
            extra_structs: self.projection_structs,
            params: self.param_types.clone(),
            locals: self.local_types.clone(),
        }
    }
}

pub fn is_copy_type(ty: &ValType) -> bool {
    matches!(
        ty,
        ValType::Double
            | ValType::Int
            | ValType::Bool
            | ValType::String
            | ValType::Native
            | ValType::PgConnectionInstance
            | ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::ClassInstance(_)
            | ValType::AnonStruct(_)
            | ValType::Nullable(_)
    )
}

pub fn is_non_copy_type(ty: &ValType) -> bool {
    matches!(
        ty,
        ValType::Struct(_) | ValType::MapInstance { .. } | ValType::ListInstance { .. }
    )
}

/// 式が参照するローカル変数を列挙（`let` の右辺・引数など「使用」）。
pub fn expr_uses_locals(expr: &Expr, out: &mut HashSet<String>) {
    match expr {
        Expr::Variable { name, .. } => {
            out.insert(name.clone());
        }
        Expr::Binary { left, right, .. } => {
            expr_uses_locals(left, out);
            expr_uses_locals(right, out);
        }
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => {
            expr_uses_locals(cond, out);
            expr_uses_locals(then_expr, out);
            expr_uses_locals(else_expr, out);
        }
        Expr::Call { args, .. } => {
            for a in args {
                expr_uses_locals(a, out);
            }
        }
        Expr::MethodCall { receiver, args, .. } => {
            expr_uses_locals(receiver, out);
            for a in args {
                expr_uses_locals(a, out);
            }
        }
        Expr::Field { object, .. } => expr_uses_locals(object, out),
        Expr::Index { object, index } => {
            expr_uses_locals(object, out);
            expr_uses_locals(index, out);
        }
        Expr::Assign { value, .. } => expr_uses_locals(value, out),
        Expr::StructLit { fields, .. } => {
            for (_, e) in fields {
                expr_uses_locals(e, out);
            }
        }
        Expr::New {
            entries,
            struct_fields,
            ..
        } => {
            for (k, v) in entries {
                expr_uses_locals(k, out);
                expr_uses_locals(v, out);
            }
            for (_, e) in struct_fields {
                expr_uses_locals(e, out);
            }
        }
        Expr::AnonStructLit { fields } => {
            for (_, e) in fields {
                expr_uses_locals(e, out);
            }
        }
        Expr::ArrayLit { elements } | Expr::TupleLit { elements } => {
            for e in elements {
                expr_uses_locals(e, out);
            }
        }
        Expr::Number(_) | Expr::Int(_) | Expr::Bool(_) | Expr::Null | Expr::String(_) | Expr::This => {
        }
    }
}

pub fn check_expr_uses_locals(
    expr: &Expr,
    where_at: &str,
    moved_locals: &HashSet<String>,
) -> Result<(), Diagnostic> {
    let mut names = HashSet::new();
    expr_uses_locals(expr, &mut names);
    for name in names {
        if moved_locals.contains(&name) {
            return Err(err(
                where_at,
                format!(
                    "変数 `{name}` は所有権が移動済みのため参照できません（`return` で非コピー型を返した後など）"
                ),
            ));
        }
    }
    Ok(())
}

/// `return` 式の所有権規則。非コピー型ローカルのムーブを `moved_locals` に記録する。
pub fn check_return_ownership(
    ctx: &mut OwnershipCtx<'_>,
    expr: &Expr,
    where_at: &str,
    moved_locals: &mut HashSet<String>,
) -> Result<(), Diagnostic> {
    if let Expr::Field { object, field } = expr {
        if matches!(object.as_ref(), Expr::This) {
            return Err(err(
                where_at,
                format!(
                    "インスタンスフィールド `this.{field}` を return できません（DI 注入オブジェクトはインスタンスが所有）"
                ),
            ));
        }
    }
    let ty = infer_expr(&mut ctx.types_ctx(), expr, where_at)?;
    if is_copy_type(&ty) {
        return Ok(());
    }
    if !is_non_copy_type(&ty) {
        return Ok(());
    }
    match classify_non_copy_return(ctx, expr, where_at)? {
        NonCopyReturn::MoveLocal(name) => {
            if moved_locals.contains(&name) {
                return Err(err(
                    where_at,
                    format!("変数 `{name}` はすでに所有権が移動しています"),
                ));
            }
            moved_locals.insert(name);
            Ok(())
        }
        NonCopyReturn::Fresh => Ok(()),
        NonCopyReturn::Forbidden(msg) => Err(err(where_at, msg)),
    }
}

enum NonCopyReturn {
    MoveLocal(String),
    Fresh,
    Forbidden(String),
}

fn classify_non_copy_return(
    ctx: &mut OwnershipCtx<'_>,
    expr: &Expr,
    where_at: &str,
) -> Result<NonCopyReturn, Diagnostic> {
    match expr {
        Expr::Variable { name, span } => {
            if ctx.locals.contains(name) && !ctx.params.contains(name) {
                return Ok(NonCopyReturn::MoveLocal(name.clone()));
            }
            if ctx.params.contains(name) {
                return Ok(NonCopyReturn::Forbidden(format!(
                    "引数 `{name}` 由来の非コピー型を return できません"
                )));
            }
            Err(span_diag(
                span,
                format!("return する非コピー型の出所が不明です（{where_at}）"),
            ))
        }
        Expr::New { .. } => Ok(NonCopyReturn::Fresh),
        Expr::MethodCall { receiver, .. } if is_di_service_receiver(receiver) => {
            Ok(NonCopyReturn::Fresh)
        }
        Expr::Index { .. } => Ok(NonCopyReturn::Forbidden(
            "リスト要素を return できません（MVP）".to_string(),
        )),
        Expr::Field { object, field } => {
            if matches!(object.as_ref(), Expr::This) {
                return Ok(NonCopyReturn::Forbidden(format!(
                    "インスタンスフィールド `this.{field}` を return できません（DI 注入オブジェクトはインスタンスが所有）"
                )));
            }
            if let Expr::Variable { name, .. } = object.as_ref() {
                if ctx.params.contains(name) {
                    let field_ty = infer_expr(&mut ctx.types_ctx(), expr, where_at)?;
                    if is_non_copy_type(&field_ty) {
                        return Ok(NonCopyReturn::Forbidden(format!(
                            "引数 `{name}.{field}` 由来の非コピー型を return できません"
                        )));
                    }
                    return Ok(NonCopyReturn::Forbidden(format!(
                        "引数 `{name}` 経由のフィールド `.{field}` を return できません"
                    )));
                }
                if ctx.locals.contains(name) && !ctx.params.contains(name) {
                    let field_ty = infer_expr(&mut ctx.types_ctx(), expr, where_at)?;
                    if is_non_copy_type(&field_ty) {
                        return Ok(NonCopyReturn::Forbidden(format!(
                            "struct ローカル `{name}` の非コピーフィールド `.{field}` は return できません（`{name}` 全体を return してください）"
                        )));
                    }
                }
            }
            Ok(NonCopyReturn::Forbidden(
                "この式から非コピー型を return できません".to_string(),
            ))
        }
        _ => Ok(NonCopyReturn::Forbidden(
            "非コピー型の return はローカル変数・`new …` のみです（MVP）".to_string(),
        )),
    }
}

/// `this.<注入フィールド>.メソッド()` の戻り（Router → Controller 委譲など）。
fn is_di_service_receiver(receiver: &Expr) -> bool {
    matches!(receiver, Expr::This)
        || matches!(
            receiver,
            Expr::Field { object, .. } if matches!(object.as_ref(), Expr::This)
        )
}

fn err(where_at: &str, message: impl Into<String>) -> Diagnostic {
    Diagnostic::new(format!("{}: {}", where_at, message.into()))
}

fn span_diag(span: &Option<crate::ast::SourceSpan>, message: impl Into<String>) -> Diagnostic {
    let mut d = Diagnostic::new(message);
    if let Some(s) = span {
        d = d.at(*s);
    }
    d
}