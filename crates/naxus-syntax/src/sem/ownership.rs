//! 所有権・ムーブの静的チェック（MVP）。

use std::collections::HashSet;

use crate::ast::Expr;
use crate::diagnostic::Diagnostic;
use crate::sem::types::{infer_expr, MethodTypes, ValType};

/// 子ブロックには複製を渡す。外に持ち出すのは継続する経路のムーブだけ。
#[derive(Clone, Default)]
pub(super) struct Ownership {
    pub moved: HashSet<String>,
    borrowed: HashSet<String>,
    // 借用先がスコープを抜けるまで、所有元を短いスコープへ移せない。
    borrowed_owners: HashSet<String>,
}

fn is_non_copy_type(ty: &ValType) -> bool {
    match ty {
        ValType::Struct(_) | ValType::MapInstance { .. } | ValType::ListInstance { .. } => true,
        ValType::Nullable(inner) => is_non_copy_type(inner),
        _ => false,
    }
}

impl Ownership {
    /// クエリの中間式を単独で型推論せずに、全ての部分式の使用を検査する。
    pub fn check_uses(
        &self,
        expr: &Expr,
        types: &mut MethodTypes<'_>,
        where_at: &str,
    ) -> Result<(), Diagnostic> {
        let mut check = |e: &Expr| self.check_uses(e, types, where_at);
        match expr {
            Expr::Variable { name, span } => {
                if self.moved.contains(name) {
                    return Err(span_diag(
                        span,
                        format!("変数 `{name}` は所有権が移動済みのため参照できません"),
                    ));
                }
            }
            Expr::Assign { name, value } => {
                check(value)?;
                if types.locals.get(name).is_some_and(is_non_copy_type) {
                    return Err(err(
                        where_at,
                        format!("非コピー型の変数 `{name}` には再代入できません"),
                    ));
                }
            }
            Expr::Binary { left, right, .. } => {
                check(left)?;
                check(right)?;
            }
            Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } => {
                check(cond)?;
                check(then_expr)?;
                check(else_expr)?;
            }
            Expr::Call { args, .. } | Expr::MethodCall { args, .. } => {
                if let Expr::MethodCall { receiver, .. } = expr {
                    check(receiver)?;
                }
                args.iter().try_for_each(check)?;
            }
            Expr::Field { object, .. } => check(object)?,
            Expr::Index { object, index } => {
                check(object)?;
                check(index)?;
            }
            Expr::StructLit { fields, .. }
            | Expr::AnonStructLit { fields }
            | Expr::New {
                struct_fields: fields,
                ..
            } => {
                if let Expr::New { entries, .. } = expr {
                    for (key, value) in entries {
                        check(key)?;
                        check(value)?;
                    }
                }
                for (field, value) in fields {
                    self.check_uses(value, types, where_at)?;
                    // コレクションのポインタを別の所有者に複製しない。
                    if matches!(
                        value,
                        Expr::Variable { .. } | Expr::Field { .. } | Expr::Ternary { .. }
                    ) && matches!(
                        infer_expr(types, value, where_at)?,
                        ValType::ListInstance { .. } | ValType::MapInstance { .. }
                    ) {
                        return Err(err(
                            where_at,
                            format!("フィールド `{field}` に借用中のコレクションを格納できません"),
                        ));
                    }
                }
            }
            Expr::ArrayLit { elements } | Expr::TupleLit { elements } => {
                elements.iter().try_for_each(check)?;
            }
            Expr::Number(_)
            | Expr::Int(_)
            | Expr::Bool(_)
            | Expr::Null
            | Expr::String(_)
            | Expr::This => {}
        }
        Ok(())
    }

    pub fn bind(
        &mut self,
        name: &str,
        ty: &ValType,
        init: Option<&Expr>,
        params: &HashSet<String>,
        where_at: &str,
    ) -> Result<(), Diagnostic> {
        if !is_non_copy_type(ty) {
            return Ok(());
        }
        match init {
            Some(Expr::Variable { name, .. }) => self.move_local(name, params, "let", where_at),
            Some(expr @ (Expr::Field { .. } | Expr::Index { .. })) => {
                if !matches!(ty, ValType::Struct(_)) {
                    return Err(err(
                        where_at,
                        "借用したコレクションは所有元のフィールドを通じて参照してください",
                    ));
                }
                self.borrowed.insert(name.to_owned());
                self.borrow_source(expr);
                Ok(())
            }
            Some(Expr::New { .. } | Expr::TupleLit { .. } | Expr::MethodCall { .. }) => Ok(()),
            None => Err(err(
                where_at,
                format!("非コピー型の変数 `{name}` には初期化式が必要です"),
            )),
            _ => Err(err(
                where_at,
                format!("変数 `{name}` の初期化式の所有権を決定できません"),
            )),
        }
    }

    fn borrow_source(&mut self, expr: &Expr) {
        match expr {
            Expr::Variable { name, .. } => {
                self.borrowed_owners.insert(name.clone());
            }
            Expr::Field { object, .. } | Expr::Index { object, .. } => self.borrow_source(object),
            Expr::Ternary {
                then_expr,
                else_expr,
                ..
            } => {
                self.borrow_source(then_expr);
                self.borrow_source(else_expr);
            }
            _ => {} // 一時値にはムーブを禁止する名前付き所有元がない。
        }
    }

    pub fn check_return(
        &mut self,
        expr: &Expr,
        ty: &ValType,
        params: &HashSet<String>,
        where_at: &str,
    ) -> Result<(), Diagnostic> {
        if !is_non_copy_type(ty) {
            return Ok(());
        }
        match expr {
            Expr::Variable { name, .. } => self.move_local(name, params, "return", where_at),
            Expr::New { .. } => Ok(()),
            Expr::MethodCall { receiver, .. }
                if matches!(receiver.as_ref(), Expr::This)
                    || matches!(receiver.as_ref(), Expr::Field { object, .. } if matches!(object.as_ref(), Expr::This)) =>
            {
                Ok(())
            }
            Expr::Index { .. } => Err(err(where_at, "借用したリスト要素を return できません")),
            Expr::Field { field, .. } => Err(err(
                where_at,
                format!("借用した非コピーフィールド `.{field}` は return できません"),
            )),
            _ => Err(err(where_at, "この式から非コピー型を return できません")),
        }
    }

    // 呼び出し側で式全体の使用と型を検査してから、直接の let / return だけを消費する。
    fn move_local(
        &mut self,
        name: &str,
        params: &HashSet<String>,
        operation: &str,
        where_at: &str,
    ) -> Result<(), Diagnostic> {
        if params.contains(name) {
            return Err(err(
                where_at,
                format!("引数 `{name}` 由来の非コピー型の所有権を {operation} で移動できません"),
            ));
        }
        if self.borrowed.contains(name) {
            return Err(err(
                where_at,
                format!("借用した変数 `{name}` の所有権を {operation} で移動できません"),
            ));
        }
        if self.borrowed_owners.contains(name) {
            return Err(err(
                where_at,
                format!("変数 `{name}` は借用中のため所有権を移動できません"),
            ));
        }
        self.moved.insert(name.to_owned());
        Ok(())
    }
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
