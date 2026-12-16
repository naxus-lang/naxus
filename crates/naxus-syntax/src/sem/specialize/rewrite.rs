//! Substitute types without duplicating value expressions. After checking, replace
//! calls and constructors with the exact symbols selected by the frontend.
use super::*;
use crate::ast::{Block, Stmt};

struct Rewrite<'a> {
    params: &'a [String],
    args: &'a [String],
    types: Option<&'a mut HashMap<String, StructDecl>>,
    uses: Option<&'a Uses>,
}

pub(super) fn prepare(
    m: &mut MethodDecl,
    params: &[String],
    args: &[String],
    types: &mut HashMap<String, StructDecl>,
) -> Result<(), Diagnostic> {
    let mut pass = Rewrite {
        params,
        args,
        types: Some(types),
        uses: None,
    };
    for ty in m
        .params
        .iter_mut()
        .map(|p| &mut p.type_name)
        .chain(&mut m.return_type_name)
    {
        *ty = pass.subst(ty)?;
        if let Some((base, mut args)) = split_angle_type(ty) {
            pass.collection(&base, &mut args)?;
            *ty = format!("{base}<{}>", args.join(", "));
        }
    }
    pass.block(&mut m.body)
}

pub(super) fn apply(m: &mut MethodDecl, uses: &Uses) {
    if uses.calls.is_empty() && uses.constructors.is_empty() {
        return;
    }
    let mut pass = Rewrite {
        params: &[],
        args: &[],
        types: None,
        uses: Some(uses),
    };
    pass.block(&mut m.body)
        .expect("symbol replacement does not substitute types");
}

impl Rewrite<'_> {
    fn subst(&self, ty: &str) -> Result<String, Diagnostic> {
        substitute_type_ref(ty, self.params, self.args)
    }
    fn collection(&mut self, base: &str, args: &mut [String]) -> Result<(), Diagnostic> {
        if !matches!(base, "List" | "Map" | "Ref" | "MutRef" | "Ptr") {
            return Ok(());
        }
        let Some(types) = self.types.as_deref_mut() else {
            return Ok(());
        };
        for ty in args {
            if let Some((name, nested)) = split_angle_type(ty)
                && let Some(decl) = types.get(&name)
            {
                let mut fresh = HashMap::new();
                *ty = super::super::generics::ensure_monomorph_in_map(
                    &mut fresh, types, decl, &nested,
                )?;
                types.extend(fresh);
            }
        }
        Ok(())
    }
    fn type_ref(&mut self, name: &mut String, args: &mut Vec<String>) -> Result<(), Diagnostic> {
        if self.types.is_none() {
            return Ok(());
        }
        if args.is_empty() {
            let ty = self.subst(name)?;
            (*name, *args) = split_angle_type(&ty).unwrap_or((ty, vec![]));
        } else {
            for arg in args.iter_mut() {
                *arg = self.subst(arg)?;
            }
        }
        self.collection(name, args)
    }
    fn block(&mut self, b: &mut Block) -> Result<(), Diagnostic> {
        for stmt in &mut b.stmts {
            self.stmt(stmt)?;
        }
        Ok(())
    }
    fn stmt(&mut self, s: &mut Stmt) -> Result<(), Diagnostic> {
        match s {
            Stmt::Let { type_ann, init, .. } => {
                if let Some(t) = type_ann {
                    self.type_ref(&mut t.name, &mut t.type_args)?;
                }
                if let Some(e) = init {
                    self.expr(e)?;
                }
            }
            Stmt::Expr(e) | Stmt::Return(e) | Stmt::Throw(e) | Stmt::SetField { value: e, .. } => {
                self.expr(e)?
            }
            Stmt::WithScope { body, .. } | Stmt::Block(body) => self.block(body)?,
            Stmt::Match { subject, arms } => {
                self.expr(subject)?;
                for arm in arms {
                    self.block(&mut arm.body)?;
                }
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                self.expr(cond)?;
                self.block(then_branch)?;
                if let Some(b) = else_branch {
                    self.block(b)?;
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => {
                if let Some(i) = init {
                    self.stmt(i)?;
                }
                if let Some(c) = cond {
                    self.expr(c)?;
                }
                if let Some(s) = step {
                    self.expr(s)?;
                }
                self.block(body)?;
            }
        }
        Ok(())
    }
    fn expr(&mut self, e: &mut Expr) -> Result<(), Diagnostic> {
        match e {
            Expr::Variant { args, .. } => {
                for arg in args.iter_mut().flatten() {
                    self.expr(arg)?;
                }
            }
            Expr::New {
                type_name,
                type_args,
                entries,
                struct_fields,
                field_map,
                span,
                ..
            } => {
                self.type_ref(type_name, type_args)?;
                if let (Some(uses), Some(s)) = (self.uses, span)
                    && let Some(name) = uses.constructors.get(&(s.line, s.column))
                {
                    type_name.clone_from(name);
                    type_args.clear();
                }
                for (k, v) in entries {
                    self.expr(k)?;
                    self.expr(v)?;
                }
                for (_, v) in struct_fields {
                    self.expr(v)?;
                }
                if let Some(map) = field_map {
                    self.expr(&mut map.body)?;
                }
            }
            Expr::MethodCall {
                method,
                receiver,
                type_args,
                args,
                span,
            } => {
                if let (Some(uses), Some(s)) = (self.uses, span)
                    && let Some(key) = uses.calls.get(&(s.line, s.column))
                {
                    *method = key.symbol();
                    type_args.clear();
                } else if !self.params.is_empty() {
                    for arg in type_args {
                        *arg = self.subst(arg)?;
                    }
                }
                self.expr(receiver)?;
                for arg in args {
                    self.expr(arg)?;
                }
            }
            Expr::Call { callee, args } => {
                if self.params.contains(callee) {
                    *callee = self.subst(callee)?;
                }
                for arg in args {
                    self.expr(arg)?;
                }
            }
            Expr::TupleLit { elements } | Expr::ArrayLit { elements } => {
                for v in elements {
                    self.expr(v)?;
                }
            }
            Expr::StructLit { type_name, fields } => {
                if self.params.contains(type_name) {
                    *type_name = self.subst(type_name)?;
                }
                for (_, v) in fields {
                    self.expr(v)?;
                }
            }
            Expr::AnonStructLit { fields } => {
                for (_, v) in fields {
                    self.expr(v)?;
                }
            }
            Expr::Binary { left, right, .. }
            | Expr::Index {
                object: left,
                index: right,
            } => {
                self.expr(left)?;
                self.expr(right)?;
            }
            Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            }
            | Expr::IndexAssign {
                object: cond,
                index: then_expr,
                value: else_expr,
            } => {
                self.expr(cond)?;
                self.expr(then_expr)?;
                self.expr(else_expr)?;
            }
            Expr::Field { object, .. } | Expr::Assign { value: object, .. } => self.expr(object)?,
            Expr::Variable { .. }
            | Expr::This
            | Expr::Bool(_)
            | Expr::Number(_)
            | Expr::Int(_)
            | Expr::Null
            | Expr::String(_) => {}
        }
        Ok(())
    }
}
