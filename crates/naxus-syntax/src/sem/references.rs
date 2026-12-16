//! Explicit references are non-owning. No implicit conversion from values or raw pointers.
use super::types::{MethodTypes, ValType as V, infer_expr};
use crate::{ast::Expr, diagnostic::Diagnostic};
fn scalar(t: &V) -> bool {
    matches!(t, V::Int | V::Double | V::Number(_) | V::Bool)
}
pub(super) fn reference(kind: &str, t: V) -> Result<V, Diagnostic> {
    if !scalar(&t)
        && !matches!(
            t,
            V::ListInstance { .. }
                | V::Struct(_)
                | V::Array { .. }
                | V::String
                | V::Decimal
                | V::Tag(_)
        )
    {
        return Err(Diagnostic::new("この型は参照できません"));
    }
    if kind == "MutRef" && matches!(t, V::String | V::Decimal | V::Tag(_)) {
        return Err(Diagnostic::new("所有値・enum の直接変更はできません"));
    }
    Ok(match kind {
        "Ref" => V::Ref(Box::new(t)),
        "MutRef" => V::MutRef(Box::new(t)),
        _ => V::Ptr(Box::new(t)),
    })
}
pub fn operation(op: &str) -> bool {
    op.starts_with("#ptrCast:")
        || matches!(
            op,
            "#ref"
                | "#mut"
                | "#deref"
                | "#rawRead"
                | "#store"
                | "#setField"
                | "#addressOf"
                | "#ptrAdd"
        )
}
pub(crate) fn root(expr: &Expr) -> Option<&str> {
    match expr {
        Expr::Variable { name, .. } => Some(name),
        Expr::Field { object, .. } | Expr::Index { object, .. } => root(object),
        _ => None,
    }
}
pub(super) fn infer(
    ctx: &mut MethodTypes<'_>,
    op: &str,
    args: &[Expr],
    at: &str,
) -> Result<V, Diagnostic> {
    let bad = |s: &str| Diagnostic::new(format!("{at}: {s}"));
    match (op, args) {
        ("#ref" | "#mut", [place]) => {
            let name = root(place).ok_or_else(|| bad("参照元には名前のある変数が必要です"))?;
            let mutable = op == "#mut";
            let owner = ctx
                .locals
                .get(name)
                .or_else(|| ctx.params.get(name))
                .ok_or_else(|| bad("参照元がありません"))?;
            if matches!(
                owner,
                V::View(_)
                    | V::Ptr(_)
                    | V::Nullable(_)
                    | V::ClassInstance(_)
                    | V::Object(_)
                    | V::MapInstance { .. }
            ) {
                return Err(bad("この参照元は使用できません"));
            }
            if mutable
                && !matches!(owner, V::MutRef(_))
                && (ctx.params.contains_key(name) || matches!(owner, V::Slice(_) | V::Ref(_)))
            {
                return Err(bad("通常の引数・Slice は可変参照できません"));
            }
            if ctx.params.contains_key(name)
                && !matches!(
                    owner,
                    V::Ref(_)
                        | V::MutRef(_)
                        | V::Struct(_)
                        | V::Array { .. }
                        | V::ListInstance { .. }
                        | V::Slice(_)
                )
            {
                return Err(bad("値引数を直接参照できません"));
            }
            if let Expr::Index { object, .. } = place {
                let container = match infer_expr(ctx, object, at)? {
                    V::Ref(t) | V::MutRef(t) => *t,
                    t => t,
                };
                if !matches!(object.as_ref(), Expr::Variable { .. })
                    || !matches!(
                        container,
                        V::Array { .. } | V::Slice(_) | V::ListInstance { .. }
                    )
                {
                    return Err(bad("添字参照には名前のある Array・Slice・List が必要です"));
                }
                if matches!(container, V::ListInstance { .. }) {
                    super::array::bounds_error(ctx)?;
                }
                if matches!(container, V::ListInstance { .. })
                    && !matches!(infer_expr(ctx, place, at)?, V::Struct(_))
                {
                    return Err(bad("List の要素参照には struct が必要です"));
                }
            } else {
                let mut e = place;
                while let Expr::Field { object, .. } = e {
                    e = object
                }
                if !matches!(e, Expr::Variable { .. }) {
                    return Err(bad("要素を先に参照してください"));
                }
            }
            let t = infer_expr(ctx, place, at)?;
            if matches!(t, V::ListInstance { .. }) && !matches!(place, Expr::Variable { .. }) {
                return Err(bad("List の参照には名前のある変数が必要です"));
            }
            reference(if mutable { "MutRef" } else { "Ref" }, t)
        }
        ("#deref" | "#rawRead", [a]) => {
            let inner = match infer_expr(ctx, a, at)? {
                V::Ref(t) | V::MutRef(t) => t,
                V::Ptr(t) if op == "#rawRead" => t,
                V::Ptr(_) => return Err(bad("Ptr の操作には unsafe が必要です")),
                _ => return Err(bad("デリファレンスには参照が必要です")),
            };
            if !scalar(&inner) && !matches!(*inner, V::String | V::Decimal | V::Tag(_)) {
                return Err(bad("集約値の取り出しにはフィールドか添字を使ってください"));
            }
            Ok(*inner)
        }
        ("#setField" | "#store", [lhs, rhs]) => {
            let base = if let Expr::Call { args, .. } = lhs {
                &args[0]
            } else {
                lhs
            };
            let name = root(base).ok_or_else(|| bad("参照変数を指定してください"))?;
            match ctx.locals.get(name).or_else(|| ctx.params.get(name)) {
                Some(V::MutRef(_)) => {}
                Some(V::Ptr(_)) if op == "#store" => {}
                _ => return Err(bad("書き込みには MutRef が必要です")),
            }
            let t = infer_expr(ctx, lhs, at)?;
            if !scalar(&t) || infer_expr(ctx, rhs, at)? != t {
                return Err(bad("参照先には同じ型の数値・boolean だけを書き込めます"));
            }
            Ok(V::Void)
        }
        ("#addressOf", [a]) => match infer_expr(ctx, a, at)? {
            V::MutRef(t) if scalar(&t) => Ok(V::Ptr(t)),
            V::MutRef(t) if matches!(*t, V::Array { .. }) => {
                let V::Array { element, len } = *t else {
                    unreachable!()
                };
                if len == 0 {
                    return Err(bad("空配列のアドレスは取得できません"));
                }
                Ok(V::Ptr(Box::new(element.ty())))
            }
            _ => Err(bad("addressOf には数値・配列の可変参照が必要です")),
        },
        ("#ptrAdd", [a, i]) => match infer_expr(ctx, a, at)? {
            V::Ptr(t) if scalar(&t) && infer_expr(ctx, i, at)? == V::Int => Ok(V::Ptr(t)),
            _ => Err(bad("ptrAdd には数値ポインタと int が必要です")),
        },
        (cast, [a])
            if cast.starts_with("#ptrCast:") && matches!(infer_expr(ctx, a, at)?, V::Ptr(_)) =>
        {
            let dest = cast.strip_prefix("#ptrCast:").unwrap_or("void");
            if dest == "void" {
                return Ok(V::Ptr(Box::new(V::Void)));
            }
            let t = super::types::primitive_name_to_val(dest)
                .filter(scalar)
                .ok_or_else(|| bad("ptrCast の変換先には数値・boolean・void を指定してください"))?;
            Ok(V::Ptr(Box::new(t)))
        }
        _ => Err(bad("参照演算の引数が不正です")),
    }
}

use crate::ast::SourceSpan;
use std::collections::HashSet;

#[derive(Clone, Debug, PartialEq)]
enum Part {
    Field(String),
    Index(i64),
}

/// Local and parameter names are unique within a live scope (check_stmt).
/// Unknown indices and List rows protect their entire container.
#[derive(Clone, Debug)]
pub(super) struct Loan {
    pub(super) holder: String,
    pub(super) owner: String,
    path: Vec<Part>,
    write: bool,
    origin: Option<SourceSpan>,
    external_list: bool,
    explicit: bool,
}
impl Loan {
    fn place(e: &Expr, ctx: &MethodTypes<'_>, write: bool) -> Option<Self> {
        let mut path = Vec::new();
        let mut e = e;
        loop {
            match e {
                Expr::This if !path.is_empty() => {
                    path.reverse();
                    return Some(Self {
                        holder: String::new(),
                        owner: "this".into(),
                        path,
                        write,
                        origin: None,
                        explicit: true,
                        external_list: false,
                    });
                }
                Expr::Variable { name, span } => {
                    path.reverse();
                    return Some(Self {
                        holder: String::new(),
                        owner: name.clone(),
                        path,
                        write,
                        origin: *span,
                        explicit: true,
                        external_list: matches!(ctx.params.get(name), Some(V::ListInstance { .. })),
                    });
                }
                Expr::Field { object, field } => {
                    path.push(Part::Field(field.clone()));
                    e = object
                }
                Expr::Index { object, index } | Expr::IndexAssign { object, index, .. } => {
                    if let Expr::Int(i) = index.as_ref()
                        && root(object)
                            .is_some_and(|n| matches!(ctx.locals.get(n), Some(V::Array { .. })))
                    {
                        path.push(Part::Index(*i))
                    } else {
                        path.clear()
                    }
                    e = object
                }
                _ => return None,
            }
        }
    }
    fn check(&self, active: &[Loan]) -> Result<(), Diagnostic> {
        for prev in active {
            if !(prev.explicit || self.explicit) || !(prev.write || self.write) {
                continue;
            }
            if self.owner == prev.owner && self.path.iter().zip(&prev.path).all(|(a, b)| a == b)
                || self.external_list && prev.external_list
            {
                let pos = prev
                    .origin
                    .map(|s| format!("{}:{} で", s.line, s.column))
                    .unwrap_or_default();
                let d = Diagnostic::new(format!(
                    "{} のアクセスは借用中の {} と競合します（{pos}借用開始）",
                    self.owner, prev.owner
                ));
                return Err(if let Some(s) = self.origin {
                    d.at(s)
                } else {
                    d
                });
            }
        }
        Ok(())
    }
}
// At a call boundary any explicit reference argument may be the source.
pub(super) fn sources(
    e: &Expr,
    ctx: &mut MethodTypes<'_>,
    ty: &V,
) -> Result<Vec<Loan>, Diagnostic> {
    let mut result = vec![];
    match e {
        Expr::Call { callee, args } if super::ffi::borrowed(ty) => {
            if let Some(f) = ctx.di.extern_fns.get(callee)
                && let Some(i) = f
                    .params
                    .iter()
                    .position(|p| Some(&p.name) == f.borrowed_from.as_ref())
                && let Some(v) = args.get(i)
            {
                result.extend(Loan::place(v, ctx, false))
            }
        }
        Expr::Call { callee, args } if matches!(callee.as_str(), "#ref" | "#mut") => {
            result.extend(Loan::place(&args[0], ctx, callee == "#mut"))
        }
        Expr::Ternary {
            then_expr,
            else_expr,
            ..
        } if matches!(ty, V::Slice(_)) => {
            result.extend(sources(then_expr, ctx, ty)?);
            result.extend(sources(else_expr, ctx, ty)?);
        }
        Expr::Variable { .. } | Expr::Field { .. } => {
            result.extend(Loan::place(e, ctx, matches!(ty, V::MutRef(_))))
        }
        Expr::MethodCall {
            receiver, method, ..
        } if method == "slice" && matches!(ty, V::Slice(_)) => {
            if let Some(l) = Loan::place(receiver, ctx, false) {
                result.push(l)
            } else if matches!(receiver.as_ref(), Expr::MethodCall { .. }) {
                result.extend(sources(receiver, ctx, ty)?)
            } else {
                return Err(Diagnostic::new("一時値を借用する Slice は保持できません"));
            }
        }
        Expr::MethodCall { args, .. } => {
            for a in args {
                let t = infer_expr(ctx, a, "参照元")?;
                if matches!(t, V::Ref(_) | V::MutRef(_)) {
                    result.extend(sources(a, ctx, &t)?)
                }
            }
        }
        Expr::New { struct_fields, .. } if matches!(ty, V::View(_)) => {
            for (_, a) in struct_fields {
                let t = infer_expr(ctx, a, "view")?;
                if matches!(t, V::Ref(_) | V::Slice(_)) {
                    result.extend(sources(a, ctx, &t)?)
                }
            }
        }
        _ => {}
    }
    if result.is_empty() && !matches!(ty, V::View(_)) {
        return Err(Diagnostic::new("参照返却・初期化の参照元を特定できません"));
    }
    Ok(result)
}
pub(super) struct Access<'a, 'b> {
    pub loans: &'a mut Vec<Loan>,
    pub types: &'a mut MethodTypes<'b>,
    pub without_initializer: &'a HashSet<String>,
    pub borrowed: &'a HashSet<String>,
    pub owners: &'a HashSet<String>,
}
impl Access<'_, '_> {
    fn ty(&self, n: &str) -> Option<&V> {
        self.types
            .locals
            .get(n)
            .or_else(|| self.types.params.get(n))
    }
    fn indices(&mut self, e: &Expr) -> Result<(), Diagnostic> {
        match e {
            Expr::Index { object, index } => {
                self.indices(object)?;
                self.visit(index, false)
            }
            Expr::Field { object, .. } => self.indices(object),
            _ => Ok(()),
        }
    }
    fn access(&mut self, e: &Expr, write: bool, hold: bool) -> Result<(), Diagnostic> {
        self.indices(e)?;
        if let Some(mut l) = Loan::place(e, self.types, write) {
            l.explicit = hold;
            if hold && self.without_initializer.contains(&l.owner) {
                return Err(Diagnostic::new("参照元には初期化式が必要です"));
            }
            if write
                && !hold
                && self.owners.contains(&l.owner)
                && matches!(self.ty(&l.owner), Some(V::MutRef(_)))
            {
                return Err(Diagnostic::new("参照先はすでに借用されています"));
            }
            if write && hold && (self.borrowed.contains(&l.owner) || self.owners.contains(&l.owner))
            {
                return Err(Diagnostic::new(format!(
                    "{} はすでに借用されています",
                    l.owner
                )));
            }
            l.check(self.loans)?;
            if hold {
                self.loans.push(l)
            }
        }
        Ok(())
    }
    /// An earlier argument is already live during evaluation of later arguments.
    fn argument(&mut self, e: &Expr) -> Result<(), Diagnostic> {
        if let Expr::MethodCall {
            receiver, method, ..
        } = e
            && method == "slice"
        {
            self.visit(e, false)?;
            if let Some(mut l) = Loan::place(receiver, self.types, false) {
                l.explicit = false;
                self.loans.push(l)
            }
            return Ok(());
        }
        if let Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } = e
        {
            self.visit(cond, false)?;
            self.argument(then_expr)?;
            return self.argument(else_expr);
        }
        if let Some(name) = root(e) {
            let t = self.ty(name);
            if matches!(e, Expr::Variable { .. })
                && matches!(t, Some(V::ListInstance { .. } | V::MapInstance { .. }))
            {
                let mut l = Loan::place(e, self.types, true).unwrap();
                l.explicit = false;
                l.check(self.loans)?;
                self.loans.push(l);
                return Ok(());
            }
            if matches!(e, Expr::Variable { .. }) && matches!(t, Some(V::MutRef(_))) {
                return self.access(e, true, true);
            }
            if matches!(t, Some(V::Array { .. } | V::Struct(_))) && !matches!(e, Expr::Index { .. })
            {
                self.indices(e)?;
                let mut l = Loan::place(e, self.types, false).unwrap();
                l.explicit = false;
                if self.types.params.contains_key(name)
                    && self.loans.iter().any(|l| l.explicit && l.external_list)
                {
                    return Err(Diagnostic::new(
                        "引数の List の借用と競合する可能性があります",
                    ));
                }
                l.check(self.loans)?;
                self.loans.push(l);
                return Ok(());
            }
        }
        self.visit(e, false)
    }
    pub fn visit(&mut self, e: &Expr, write: bool) -> Result<(), Diagnostic> {
        match e {
            Expr::Call { callee, args } if matches!(callee.as_str(), "#ref" | "#mut") => {
                self.access(&args[0], callee == "#mut", true)?;
            }
            Expr::Call { callee, args } if matches!(callee.as_str(), "#store" | "#setField") => {
                self.visit(&args[0], true)?;
                self.visit(&args[1], false)?;
            }
            Expr::Call { callee, args } if matches!(callee.as_str(), "#deref" | "#rawRead") => {
                self.visit(&args[0], write)?
            }
            Expr::MethodCall {
                receiver,
                method,
                args,
                ..
            } => {
                let count = self.loans.len();
                if self.loans.iter().any(|l| l.owner == "this")
                    && !matches!(receiver.as_ref(),Expr::Variable{name,..} if name=="console")
                {
                    return Err(Diagnostic::new(
                        "C の借用中に this の資源を変更する可能性があります",
                    ));
                }
                // Only built-in readers are pure. User methods can have the same spelling.
                let mutating = match root(receiver).and_then(|n| self.ty(n)) {
                    Some(V::ListInstance { .. } | V::MapInstance { .. }) => {
                        !matches!(method.as_str(), "length" | "contains" | "indexOf")
                    }
                    Some(
                        V::View(_)
                        | V::Array { .. }
                        | V::Slice(_)
                        | V::String
                        | V::Ref(_)
                        | V::MutRef(_),
                    ) => false,
                    _ => true,
                };
                self.visit(receiver, mutating)?;
                for a in args {
                    if let Expr::Variable { name, .. } = a
                        && self
                            .ty(name)
                            .is_some_and(|ty| matches!(super::ffi::inner(ty), V::NativeHandle(_)))
                    {
                        self.access(a, true, true)?;
                        continue;
                    }
                    self.argument(a)?
                }
                // A borrowed List parameter may also be reachable through the receiver
                // (including this), another parameter or an implicit struct field borrow.
                if self.loans.iter().any(|l| l.explicit && l.external_list) && mutating {
                    let local_only = root(receiver).is_some_and(|n| {
                        !self.types.params.contains_key(n)
                            && !self.borrowed.contains(n)
                            && !matches!(self.ty(n), Some(V::Object(_) | V::ClassInstance(_)))
                    });
                    if !local_only {
                        return Err(Diagnostic::new(
                            "引数の List の借用と競合する可能性がある呼び出しです",
                        ));
                    }
                }
                if self.loans.len() > count {
                    self.loans.truncate(count);
                    // A returned loan survives until the enclosing expression ends.
                    if let Ok(t @ (V::Ref(_) | V::MutRef(_))) =
                        infer_expr(self.types, e, "借用検査")
                    {
                        self.loans.extend(sources(e, self.types, &t)?);
                    }
                }
            }
            Expr::Call { callee, args } => {
                let count = self.loans.len();
                let f = self.types.di.extern_fns.get(callee).filter(|f| f.c_abi);
                for (i, a) in args.iter().enumerate() {
                    if f.and_then(|f| f.params.get(i))
                        .is_some_and(|p| p.type_name.starts_with("NativeHandle<"))
                    {
                        self.access(a, true, true)?;
                    } else if (callee == "cStrings"
                        || f.and_then(|f| f.params.get(i)).is_some_and(|p| {
                            matches!(p.type_name.trim_end_matches('?'), "CStr" | "CBytes")
                        }))
                        && matches!(a, Expr::Variable { .. } | Expr::Field { .. })
                    {
                        self.access(a, false, true)?;
                    } else {
                        self.argument(a)?
                    }
                }
                if callee != "cStrings" {
                    self.loans.truncate(count);
                }
                if let Some(f) = f
                    && f.borrowed_from.is_some()
                {
                    self.loans.extend(sources(
                        e,
                        self.types,
                        &crate::extern_return_type(self.types.di, f)?,
                    )?);
                }
            }
            Expr::Variable { .. } | Expr::Field { .. } | Expr::Index { .. }
                if root(e).is_some() =>
            {
                if !self.loans.is_empty() {
                    self.access(e, write, false)?
                } else {
                    self.indices(e)?
                }
            }
            Expr::Field { object, .. } => self.visit(object, write)?,
            Expr::Index { object, index } => {
                self.visit(object, write)?;
                self.visit(index, false)?
            }
            Expr::IndexAssign {
                object,
                index,
                value,
            } => {
                if let Some(n) = root(object)
                    && matches!(self.ty(n), Some(V::Ref(_)))
                {
                    return Err(Diagnostic::new("Ref は読み取り専用です"));
                }
                if self.loans.iter().any(|l| l.explicit && l.external_list)
                    && !matches!(object.as_ref(),Expr::Variable{name,..} if self.types.locals.contains_key(name) && !self.borrowed.contains(name))
                {
                    return Err(Diagnostic::new(
                        "引数の List の借用と競合する可能性がある添字代入です",
                    ));
                }
                if !self.loans.is_empty()
                    && let Some(mut target) = Loan::place(e, self.types, true)
                {
                    target.explicit = false;
                    target.check(self.loans)?;
                    self.indices(object)?;
                } else {
                    self.visit(object, true)?
                }
                self.visit(index, false)?;
                self.visit(value, false)?;
            }
            Expr::Assign { name, value } => {
                if self.ty(name).is_some_and(super::ffi::restricted)
                    || matches!(
                        self.ty(name),
                        Some(V::View(_) | V::Ref(_) | V::MutRef(_) | V::Ptr(_))
                    )
                {
                    return Err(Diagnostic::new("参照の再代入はできません"));
                }
                self.visit(
                    &Expr::Variable {
                        name: name.clone(),
                        span: None,
                    },
                    true,
                )?;
                self.visit(value, false)?
            }
            Expr::Binary { left, right, .. } => {
                self.visit(left, false)?;
                self.visit(right, false)?
            }
            Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } => {
                self.visit(cond, false)?;
                self.visit(then_expr, write)?;
                self.visit(else_expr, write)?
            }
            Expr::Variant { args, .. } => {
                for a in args.iter().flatten() {
                    self.visit(a, false)?
                }
            }
            Expr::New {
                entries,
                struct_fields,
                ..
            } => {
                for (k, v) in entries {
                    self.visit(k, false)?;
                    self.visit(v, false)?
                }
                for (_, v) in struct_fields {
                    let moving = matches!(v,Expr::Variable{name,..} if matches!(self.ty(name),Some(V::ListInstance{..}|V::MapInstance{..}|V::Object(_))));
                    if matches!(v,Expr::MethodCall{method,..} if method=="slice") {
                        self.argument(v)?
                    } else {
                        self.visit(v, moving)?
                    }
                }
            }
            Expr::StructLit { fields, .. } | Expr::AnonStructLit { fields } => {
                for (_, v) in fields {
                    self.visit(v, false)?
                }
            }
            Expr::ArrayLit { elements } | Expr::TupleLit { elements } => {
                for v in elements {
                    self.visit(v, false)?
                }
            }
            _ => {}
        }
        Ok(())
    }
}
