//! Resolve namespace constants while each file still has its own imports.
//! A qualified identifier contains a dot, which cannot occur in a local name.
use crate::ast::{Block, ClassDecl, Expr, Stmt};
use std::collections::{HashMap, HashSet};

pub(super) fn check_initializer(
    expr: &Expr,
    imports: &HashSet<String>,
    owner: &str,
) -> Result<(), String> {
    match expr {
        Expr::MethodCall { receiver, args, .. } => {
            let Expr::Variable { name, .. } = receiver.as_ref() else {
                return Err("const は namespace の呼び出しだけを使えます".into());
            };
            if name != owner && !imports.contains(name) {
                return Err(format!("const の {name} を import してください"));
            }
            for arg in args {
                check_initializer(arg, imports, owner)?;
            }
        }
        Expr::AnonStructLit { fields } => {
            for (_, field) in fields {
                check_initializer(field, imports, owner)?;
            }
        }
        Expr::String(_) | Expr::Number(_) | Expr::Int(_) | Expr::Bool(_) => (),
        _ => return Err("const はコンパイル時に評価できる初期化式が必要です".into()),
    }
    Ok(())
}

pub fn bind_constants(class: &mut ClassDecl, visible: &HashSet<String>) -> Result<(), String> {
    bind_names(class, visible, &HashSet::new())
}
pub(super) fn bind_names(
    class: &mut ClassDecl,
    visible: &HashSet<String>,
    enums: &HashSet<String>,
) -> Result<(), String> {
    if visible.is_empty() && enums.is_empty() {
        return Ok(());
    }
    for m in &mut class.methods {
        let mut bindings = Bindings {
            visible,
            enums,
            aliases: HashMap::new(),
            names: m.params.iter().map(|p| p.name.clone()).collect(),
        };
        bindings
            .block(&mut m.body)
            .map_err(|e| format!("class {}.{}(): {e}", class.name, m.name))?;
    }
    Ok(())
}

#[derive(Clone)]
struct Bindings<'a> {
    visible: &'a HashSet<String>,
    enums: &'a HashSet<String>,
    aliases: HashMap<String, String>,
    names: HashSet<String>,
}

impl Bindings<'_> {
    fn block(&mut self, block: &mut Block) -> Result<(), String> {
        let mut out = Vec::new();
        let spans = std::mem::take(&mut block.spans);
        for (i, mut stmt) in std::mem::take(&mut block.stmts).into_iter().enumerate() {
            if self.statement(&mut stmt)? {
                out.push(stmt);
                if let Some(span) = spans.get(i) {
                    block.spans.push(*span);
                }
            }
        }
        block.stmts = out;
        Ok(())
    }
    fn statement(&mut self, stmt: &mut Stmt) -> Result<bool, String> {
        match stmt {
            Stmt::Let {
                name,
                init,
                type_ann,
            } => {
                if let Some(expr) = init {
                    self.expr(expr)?;
                    if let Expr::Variable {
                        name: qualified, ..
                    } = expr
                    {
                        if self.visible.contains(qualified) {
                            if type_ann.is_some() || self.names.contains(name) {
                                return Err(format!("定数の別名 {name} の型指定または重複です"));
                            }
                            self.names.insert(name.clone());
                            self.aliases.insert(name.clone(), qualified.clone());
                            return Ok(false);
                        }
                    }
                }
                if self.aliases.contains_key(name) {
                    return Err(format!("定数の別名 {name} が重複しています"));
                }
                self.names.insert(name.clone());
            }
            Stmt::Throw(e) | Stmt::Expr(e) | Stmt::Return(e) | Stmt::SetField { value: e, .. } => {
                self.expr(e)?
            }
            Stmt::Block(b) => self.clone().block(b)?,
            Stmt::WithScope { binding, body, .. } => {
                let mut scope = self.clone();
                scope.names.insert(binding.clone());
                scope.aliases.remove(binding);
                scope.block(body)?;
            }
            Stmt::Match { subject, arms } => {
                self.expr(subject)?;
                for arm in arms {
                    let mut scope = self.clone();
                    if let Some(name) = &arm.binding {
                        scope.names.insert(name.clone());
                        scope.aliases.remove(name);
                    }
                    scope.block(&mut arm.body)?;
                }
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                self.expr(cond)?;
                self.clone().block(then_branch)?;
                if let Some(b) = else_branch {
                    self.clone().block(b)?;
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => {
                let mut nested = self.clone();
                if let Some(i) = init {
                    if !nested.statement(i)? {
                        *init = None;
                    }
                }
                if let Some(c) = cond {
                    nested.expr(c)?;
                }
                if let Some(s) = step {
                    nested.expr(s)?;
                }
                nested.block(body)?;
            }
        }
        Ok(true)
    }

    fn expr(&self, e: &mut Expr) -> Result<(), String> {
        match e {
            Expr::Variable { name, .. } => {
                if let Some(alias) = self.aliases.get(name) {
                    *name = alias.clone();
                }
            }
            Expr::Field { object, field } => {
                if let Expr::Variable { name, span } = object.as_ref() {
                    if !self.names.contains(name) && self.enums.contains(name) {
                        *e = Expr::Variant {
                            name: name.clone(),
                            variant: field.clone(),
                            args: None,
                            span: span.unwrap_or_default(),
                        };
                        return Ok(());
                    }
                    let qualified = format!("{name}.{field}");
                    if !self.names.contains(name) && self.visible.contains(&qualified) {
                        *e = Expr::Variable {
                            name: qualified,
                            span: *span,
                        };
                        return Ok(());
                    }
                }
                self.expr(object)?;
            }
            Expr::Assign { name, value } => {
                if self.aliases.contains_key(name) {
                    return Err(format!("定数の別名 {name} に再代入できません"));
                }
                self.expr(value)?;
            }
            Expr::MethodCall {
                receiver,
                method,
                type_args,
                args,
                span,
            } => {
                self.expr(receiver)?;
                for a in &mut *args {
                    self.expr(a)?;
                }
                if let Expr::Variable { name, .. } = receiver.as_ref()
                    && !self.names.contains(name)
                    && self.enums.contains(name)
                {
                    if !type_args.is_empty() {
                        return Err("enum の選択肢に型引数は指定できません".into());
                    }
                    *e = Expr::Variant {
                        name: name.clone(),
                        variant: method.clone(),
                        args: Some(std::mem::take(args)),
                        span: span.unwrap_or_default(),
                    };
                }
            }
            Expr::Call { args, .. }
            | Expr::ArrayLit { elements: args }
            | Expr::TupleLit { elements: args } => {
                for a in args {
                    self.expr(a)?;
                }
            }
            Expr::StructLit { fields, .. } | Expr::AnonStructLit { fields } => {
                for (_, a) in fields {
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
            Expr::New {
                entries,
                struct_fields,
                field_map,
                ..
            } => {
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
            _ => (),
        }
        Ok(())
    }
}
