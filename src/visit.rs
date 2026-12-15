use naxus_syntax::ast::{Expr, Stmt};

pub fn walk_stmts(stmts: &[Stmt], visit: &mut impl FnMut(&Expr)) {
    for s in stmts {
        match s {
            Stmt::Match { subject, arms } => {
                walk_expr(subject, visit);
                for arm in arms {
                    walk_stmts(&arm.body.stmts, visit);
                }
            }
            Stmt::Let { init: Some(e), .. } => walk_expr(e, visit),
            Stmt::Let { init: None, .. } => {}
            Stmt::Throw(e) | Stmt::Return(e) => walk_expr(e, visit),
            Stmt::SetField { value: e, .. } | Stmt::Expr(e) => walk_expr(e, visit),
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                walk_expr(cond, visit);
                walk_stmts(&then_branch.stmts, visit);
                if let Some(b) = else_branch {
                    walk_stmts(&b.stmts, visit);
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
                ..
            } => {
                if let Some(init) = init {
                    walk_stmts(std::slice::from_ref(init.as_ref()), visit);
                }
                if let Some(c) = cond {
                    walk_expr(c, visit);
                }
                if let Some(s) = step {
                    walk_expr(s, visit);
                }
                walk_stmts(&body.stmts, visit);
            }
            Stmt::WithScope { body: b, .. } | Stmt::Block(b) => walk_stmts(&b.stmts, visit),
        }
    }
}

fn walk_expr(e: &Expr, visit: &mut impl FnMut(&Expr)) {
    visit(e);
    match e {
        Expr::Variant { args: values, .. } => {
            for arg in values.iter().flatten() {
                walk_expr(arg, visit);
            }
        }
        Expr::Binary { left, right, .. } => {
            walk_expr(left, visit);
            walk_expr(right, visit);
        }
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => {
            walk_expr(cond, visit);
            walk_expr(then_expr, visit);
            walk_expr(else_expr, visit);
        }
        Expr::MethodCall { receiver, args, .. } => {
            walk_expr(receiver, visit);
            for arg in args {
                walk_expr(arg, visit);
            }
        }
        Expr::Call { args, .. } => {
            for a in args {
                walk_expr(a, visit);
            }
        }
        Expr::Field { object, .. } => walk_expr(object, visit),
        Expr::Index { object, index } => {
            walk_expr(object, visit);
            walk_expr(index, visit);
        }
        Expr::IndexAssign {
            object,
            index,
            value,
        } => {
            walk_expr(object, visit);
            walk_expr(index, visit);
            walk_expr(value, visit);
        }
        Expr::Assign { value, .. } => walk_expr(value, visit),
        Expr::AnonStructLit { fields } | Expr::StructLit { fields, .. } => {
            for (_, v) in fields {
                walk_expr(v, visit);
            }
        }
        Expr::New {
            entries,
            struct_fields,
            ..
        } => {
            for (a, b) in entries {
                walk_expr(a, visit);
                walk_expr(b, visit);
            }
            for (_, v) in struct_fields {
                walk_expr(v, visit);
            }
        }
        Expr::ArrayLit { elements } | Expr::TupleLit { elements } => {
            for e in elements {
                walk_expr(e, visit);
            }
        }
        _ => {}
    }
}
