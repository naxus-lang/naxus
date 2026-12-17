//! Discover child entry points in reachable method bodies. Opening a boundary is
//! not a ctor edge: it schedules a separate allocation, not an App dependency.

use super::{ClassDecl, HashMap, HashSet, closure_from_entry};
use crate::ast::{Block, Expr, Stmt};
use std::collections::{BTreeMap, BTreeSet};

pub(super) fn plan(
    app: &mut Vec<String>,
    scopes: &HashMap<String, String>,
    classes: &HashMap<String, ClassDecl>,
    handlers: &mut HashSet<String>,
) -> Result<BTreeMap<String, Vec<String>>, String> {
    let mut children = BTreeMap::<String, Vec<String>>::new();
    let mut seen: HashSet<_> = app.iter().cloned().collect();
    let mut pending = app.clone();
    while let Some(owner) = pending.pop() {
        let class = &classes[&owner];
        let roots = Roots::collect(class)?;
        handlers.extend(roots.handlers);
        for (kind, targets) in roots.by_kind {
            if !classes.contains_key(&kind) {
                return Err(format!("withScope: スコープの class `{kind}` がありません"));
            }
            let child = children.entry(kind.clone()).or_default();
            for root in targets {
                if scopes.get(&root) != Some(&kind) {
                    return Err(format!(
                        "resolve<{root}>(): `{root}` は @Scoped({kind}) の class ではありません"
                    ));
                }
                if seen.contains(&root) {
                    continue;
                }
                for dep in closure_from_entry(&root, classes)? {
                    if seen.insert(dep.clone()) {
                        pending.push(dep.clone());
                        if scopes.contains_key(&dep) {
                            child.push(dep);
                        } else {
                            // A parent used only by a child still has one app instance.
                            app.push(dep);
                        }
                    }
                }
            }
        }
    }
    if !children.is_empty() {
        let factory = classes
            .get("AppScope")
            .ok_or("withScope には stdlib/di/app-scope の AppScope を注入してください")?;
        if !factory.ctor_params.is_empty()
            || !factory.instance_fields.is_empty()
            || !factory.methods.is_empty()
            || !factory.decorators.is_empty()
            || !factory.type_params.is_empty()
        {
            return Err("withScope の AppScope は状態を持たない共有の境界ファクトリです（stdlib/di/app-scope）".into());
        }
    }
    Ok(children)
}

pub(super) fn references(
    owner: &ClassDecl,
) -> Result<Vec<(String, Option<crate::ast::SourceSpan>)>, String> {
    Ok(Roots::collect(owner)?.references)
}

struct Roots<'a> {
    references: Vec<(String, Option<crate::ast::SourceSpan>)>,
    owner: &'a ClassDecl,
    handlers: HashSet<String>,
    bindings: Vec<(&'a str, &'a str)>,
    by_kind: BTreeMap<String, BTreeSet<String>>,
}

impl<'a> Roots<'a> {
    fn collect(owner: &'a ClassDecl) -> Result<Self, String> {
        let mut roots = Self {
            owner,
            references: vec![],
            handlers: HashSet::new(),
            bindings: vec![],
            by_kind: BTreeMap::new(),
        };
        for method in &owner.methods {
            roots.block(&method.body)?;
        }
        Ok(roots)
    }

    fn block(&mut self, b: &'a Block) -> Result<(), String> {
        for s in &b.stmts {
            self.stmt(s)?;
        }
        Ok(())
    }

    fn stmt(&mut self, s: &'a Stmt) -> Result<(), String> {
        match s {
            Stmt::WithScope {
                field,
                scope,
                binding,
                body,
            } => {
                if scope.starts_with('#') {
                    return self.block(body);
                }
                if !self
                    .owner
                    .ctor_params
                    .iter()
                    .any(|p| p.name == *field && p.type_name == "AppScope")
                {
                    return Err(format!(
                        "{}.{}: withScope の受け手には AppScope を注入してください",
                        self.owner.name, field
                    ));
                }
                self.by_kind.entry(scope.clone()).or_default();
                self.bindings.push((binding, scope));
                self.block(body)?;
                self.bindings.pop();
            }
            Stmt::Block(b) => self.block(b)?,
            Stmt::Match { subject, arms } => {
                self.expr(subject)?;
                for arm in arms {
                    self.block(&arm.body)?;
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
                if let Some(s) = init {
                    self.stmt(s)?;
                }
                if let Some(e) = cond {
                    self.expr(e)?;
                }
                if let Some(e) = step {
                    self.expr(e)?;
                }
                self.block(body)?;
            }
            Stmt::Let { init, .. } => {
                if let Some(e) = init {
                    self.expr(e)?;
                }
            }
            Stmt::SetField { value: e, .. } | Stmt::Throw(e) | Stmt::Return(e) | Stmt::Expr(e) => {
                self.expr(e)?
            }
        }
        Ok(())
    }

    fn expr(&mut self, e: &Expr) -> Result<(), String> {
        match e {
            Expr::Arrow { .. } => {}
            Expr::Variant { args, .. } => {
                for arg in args.iter().flatten() {
                    self.expr(arg)?;
                }
            }
            Expr::MethodCall {
                receiver,
                method,
                type_args,
                args,
                span,
            } => {
                if let Expr::Variable { name, .. } = receiver.as_ref() {
                    if name == "Http" && method == "serve" {
                        if let Some(Expr::Field { field, .. }) = args.get(1) {
                            if let Some(p) =
                                self.owner.ctor_params.iter().find(|p| p.name == *field)
                            {
                                self.handlers.insert(p.type_name.clone());
                            }
                        }
                    }
                    if let Some((_, kind)) = self.bindings.iter().rev().find(|(b, _)| b == name) {
                        let [target] = type_args.as_slice() else {
                            return Err(format!(
                                "{name}.resolve<T>() には class 名が 1 個必要です"
                            ));
                        };
                        if method != "resolve" || !args.is_empty() {
                            return Err(format!(
                                "子スコープ `{name}` では resolve<T>() を呼んでください"
                            ));
                        }
                        self.references.push((target.clone(), *span));
                        self.by_kind.get_mut(*kind).unwrap().insert(target.clone());
                    }
                }
                self.expr(receiver)?;
                for a in args {
                    self.expr(a)?;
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
            Expr::IndexAssign {
                object,
                index,
                value,
            } => {
                self.expr(object)?;
                self.expr(index)?;
                self.expr(value)?;
            }
            Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } => {
                self.expr(cond)?;
                self.expr(then_expr)?;
                self.expr(else_expr)?;
            }
            Expr::Field { object, .. } | Expr::Assign { value: object, .. } => self.expr(object)?,
            Expr::Call { args, .. }
            | Expr::ArrayLit { elements: args }
            | Expr::TupleLit { elements: args } => {
                for a in args {
                    self.expr(a)?;
                }
            }
            Expr::New {
                entries,
                struct_fields,
                ..
            } => {
                for (k, v) in entries {
                    self.expr(k)?;
                    self.expr(v)?;
                }
                for (_, v) in struct_fields {
                    self.expr(v)?;
                }
            }
            Expr::StructLit { fields, .. } | Expr::AnonStructLit { fields } => {
                for (_, v) in fields {
                    self.expr(v)?;
                }
            }
            Expr::This
            | Expr::Null
            | Expr::Number(_)
            | Expr::Int(_)
            | Expr::Bool(_)
            | Expr::String(_)
            | Expr::Variable { .. } => {}
        }
        Ok(())
    }
}
