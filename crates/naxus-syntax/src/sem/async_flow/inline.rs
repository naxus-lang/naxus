use super::*;

// Only splice bodies with a single terminal return. Non-local exits must
// retain their original method boundary and cleanup chain.
pub(super) fn safe_inline(s: &Stmt) -> bool {
    match s {
        Stmt::If {
            then_branch,
            else_branch,
            ..
        } => std::iter::once(then_branch).chain(else_branch).all(|b| {
            b.stmts.iter().all(|s| {
                matches!(s, Stmt::Throw(_)) || (!matches!(s, Stmt::Return(_)) && safe_inline(s))
            })
        }),
        Stmt::For { body, .. } | Stmt::Block(body) => body
            .stmts
            .iter()
            .all(|s| !matches!(s, Stmt::Return(_)) && safe_inline(s)),
        Stmt::Match { .. } | Stmt::SetField { .. } | Stmt::WithScope { .. } | Stmt::Throw(_) => {
            false
        }
        _ => true,
    }
}
pub(super) fn checkpoints(stmts: &mut [Stmt], id: usize, index: usize, pc: &mut usize) {
    for s in stmts {
        match s {
            // Link the inner queue to this continuation only once. A
            // grandparent must not take ownership of a child's checkpoints.
            Stmt::Expr(Expr::Call { callee, args }) if callee == resume::GROUP => {
                *pc += 1;
                let Ok((inner, Resume::Group { width, spawned })) = Resume::decode(callee, args)
                else {
                    unreachable!("group produced by schedule")
                };
                *s = Resume::Nested {
                    width,
                    spawned,
                    outer: id,
                    lane: index,
                    pc: *pc,
                }
                .marker(inner);
            }
            Stmt::Expr(Expr::Call { callee, args })
                if callee == resume::WAIT && args.len() == 1 =>
            {
                let Expr::Int(target) = args[0] else {
                    unreachable!()
                };
                *pc += 1;
                *s = Resume::Wait {
                    lane: index,
                    pc: *pc,
                    target: target as usize,
                }
                .marker(id);
            }
            Stmt::Expr(Expr::Call { callee, .. }) if callee == resume::YIELD => {
                *pc += 1;
                *s = Resume::Pause {
                    lane: index,
                    pc: *pc,
                }
                .marker(id)
            }
            Stmt::Block(b) | Stmt::For { body: b, .. } => checkpoints(&mut b.stmts, id, index, pc),
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                checkpoints(&mut then_branch.stmts, id, index, pc);
                if let Some(b) = else_branch {
                    checkpoints(&mut b.stmts, id, index, pc)
                }
            }
            _ => {}
        }
    }
}
pub(super) fn clear_checkpoints(stmts: &mut [Stmt]) {
    for s in stmts {
        match s {
            Stmt::Expr(Expr::Call { callee, .. }) if callee == resume::PAUSE => {
                *s = resume::yield_now()
            }
            Stmt::Block(b) | Stmt::For { body: b, .. } => clear_checkpoints(&mut b.stmts),
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                clear_checkpoints(&mut then_branch.stmts);
                if let Some(b) = else_branch {
                    clear_checkpoints(&mut b.stmts)
                }
            }
            _ => {}
        }
    }
}

pub(super) fn borrowed(job: &Expr, root: &str) -> bool {
    match job {
        Expr::MethodCall { args, .. } | Expr::Call { args, .. } => args
            .iter()
            .any(|e| matches!(e,Expr::Variable{name,..} if name==root)),
        _ => false,
    }
}
