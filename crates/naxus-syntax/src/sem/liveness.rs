//! Backward liveness on structured control flow. Statement identities are
//! local to a single immutable method body and never enter the cache or IR.
use crate::ast::{Block, Expr, Stmt};
use std::collections::{HashMap, HashSet};
pub(super) type Live = HashSet<String>;
#[derive(Default)]
pub(super) struct Liveness(HashMap<usize, Live>);

fn uses(e: &Expr, s: &mut Live) {
    match e {
        Expr::Arrow { .. } => {}
        Expr::Variable { name, .. } => {
            s.insert(name.clone());
        }
        Expr::Assign { name, value } => {
            s.insert(name.clone());
            uses(value, s)
        }
        Expr::Call { args, .. }
        | Expr::TupleLit { elements: args }
        | Expr::ArrayLit { elements: args } => {
            for a in args {
                uses(a, s)
            }
        }
        Expr::Variant { args, .. } => {
            for a in args.iter().flatten() {
                uses(a, s)
            }
        }
        Expr::MethodCall { receiver, args, .. } => {
            uses(receiver, s);
            for a in args {
                uses(a, s)
            }
        }
        Expr::Binary { left, right, .. } => {
            uses(left, s);
            uses(right, s)
        }
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => {
            uses(cond, s);
            uses(then_expr, s);
            uses(else_expr, s)
        }
        Expr::Field { object, .. } => uses(object, s),
        Expr::Index { object, index } => {
            uses(object, s);
            uses(index, s)
        }
        Expr::IndexAssign {
            object,
            index,
            value,
        } => {
            uses(object, s);
            uses(index, s);
            uses(value, s)
        }
        Expr::New {
            entries,
            struct_fields,
            field_map,
            ..
        } => {
            for (k, v) in entries {
                uses(k, s);
                uses(v, s)
            }
            for (_, v) in struct_fields {
                uses(v, s)
            }
            if let Some(m) = field_map {
                uses(&m.body, s)
            }
        }
        Expr::StructLit { fields, .. } | Expr::AnonStructLit { fields } => {
            for (_, v) in fields {
                uses(v, s)
            }
        }
        Expr::This
        | Expr::Number(_)
        | Expr::Int(_)
        | Expr::Bool(_)
        | Expr::Null
        | Expr::String(_) => {}
    }
}
impl Liveness {
    pub fn analyze(body: &Block) -> Self {
        let mut result = Self::default();
        result.block(body, Live::new());
        result
    }
    pub fn before(&self, stmt: &Stmt) -> Option<&Live> {
        self.0.get(&std::ptr::from_ref(stmt).addr())
    }
    fn block(&mut self, b: &Block, mut next: Live) -> Live {
        for stmt in b.stmts.iter().rev() {
            next = self.statement(stmt, next)
        }
        next
    }
    fn statement(&mut self, stmt: &Stmt, mut next: Live) -> Live {
        match stmt {
            Stmt::Return(e) | Stmt::Throw(e) => {
                next.clear();
                uses(e, &mut next)
            }
            Stmt::Let { name, init, .. } => {
                next.remove(name);
                if let Some(e) = init {
                    uses(e, &mut next)
                }
            }
            Stmt::SetField { value, .. } | Stmt::Expr(value) => uses(value, &mut next),
            Stmt::Block(b) => next = self.block(b, next),
            Stmt::WithScope { body, .. } => {
                next.extend(self.block(body, next.clone()));
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                let yes = self.block(then_branch, next.clone());
                if let Some(b) = else_branch {
                    next = self.block(b, next)
                }
                next.extend(yes);
                uses(cond, &mut next)
            }
            Stmt::Match { subject, arms } => {
                let after = std::mem::take(&mut next);
                for arm in arms {
                    next.extend(self.block(&arm.body, after.clone()))
                }
                uses(subject, &mut next)
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => {
                if let Some(e) = cond {
                    uses(e, &mut next)
                }
                loop {
                    let mut back = next.clone();
                    if let Some(e) = step {
                        uses(e, &mut back)
                    }
                    let before = self.block(body, back);
                    let count = next.len();
                    next.extend(before);
                    if count == next.len() {
                        break;
                    }
                }
                if let Some(i) = init {
                    next = self.statement(i, next)
                }
            }
        }
        self.0.insert(std::ptr::from_ref(stmt).addr(), next.clone());
        next
    }
}
