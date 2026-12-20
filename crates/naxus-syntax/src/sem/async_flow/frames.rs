use super::*;

pub(super) fn uniform_prefix(pass: &Lower<'_>, jobs: &[(String, Expr)]) -> bool {
    let Expr::MethodCall {
        receiver, method, ..
    } = &jobs[0].1
    else {
        return false;
    };
    if !matches!(**receiver,Expr::This) || !pass.class.decorators.is_empty() ||
        !jobs.iter().all(|(_,e)|matches!(e,Expr::MethodCall{receiver,method:m,..} if matches!(**receiver,Expr::This)&&m==method)){return false;}
    let Some(m) = pass.method(&jobs[0].1) else {
        return false;
    };
    if !m.decorators.is_empty() || !m.is_async || template(&m) {
        return false;
    }
    fn empty_turn(s: &Stmt) -> bool {
        matches!(s,Stmt::Expr(e) if matches!(await_arg(e).and_then(task),Some(("yield",[]))))
    }
    fn empty_rounds(s: &Stmt) -> bool {
        if empty_turn(s) {
            return true;
        }
        let Stmt::For {
            init: Some(init),
            cond: Some(Expr::Binary { op, left, right }),
            step: Some(Expr::Assign { name, value }),
            body,
        } = s
        else {
            return false;
        };
        let same = |e: &Expr| matches!(e,Expr::Variable{name:n,..} if n==name);
        matches!(&**init,Stmt::Let{name:n,init:Some(Expr::Int(0)),type_ann:None} if n==name)
            && op == "<"
            && same(left)
            && matches!(**right, Expr::Int(_))
            && matches!(&**value,Expr::Binary{op,left,right} if op=="+" && same(left) && matches!(**right,Expr::Int(1)))
            && body.stmts.iter().all(empty_turn)
    }
    let prefix = m.body.stmts.iter().take_while(|s| empty_rounds(s)).count();
    let mut suspended = false;
    crate::visit::walk_stmts(&m.body.stmts[prefix..], &mut |e| {
        suspended |= await_arg(e).is_some() || task(e).is_some()
    });
    prefix > 0 && !suspended
}

// Convert a returning if/else (including a guard followed by a tail)
// to an assignment on each path. Never let a child return from its parent.
pub(super) fn lower_returns(b: &mut Block, slot: &str) -> Result<()> {
    let bad = || err("すべての分岐を return で終了してください");
    for i in 0..b.stmts.len() {
        let last = i + 1 == b.stmts.len();
        match &b.stmts[i] {
            Stmt::Return(_) if last => {
                let Some(Stmt::Return(value)) = b.stmts.pop() else {
                    unreachable!()
                };
                b.stmts.push(Stmt::Expr(Expr::Assign {
                    name: slot.into(),
                    value: Box::new(value),
                }));
                return Ok(());
            }
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } if !crate::sem::object::block_returns(then_branch).is_empty() => {
                if !last && else_branch.is_some() {
                    return Err(bad());
                }
                let tail = block(b.stmts.split_off(i + 1));
                b.spans.truncate(i + 1);
                let Stmt::If {
                    then_branch,
                    else_branch,
                    ..
                } = &mut b.stmts[i]
                else {
                    unreachable!()
                };
                lower_returns(then_branch, slot)?;
                lower_returns(else_branch.get_or_insert(tail), slot)?;
                return Ok(());
            }
            stmt if safe_inline(stmt) && !matches!(stmt, Stmt::Return(_)) => {}
            _ => return Err(bad()),
        }
    }
    Err(bad())
}

// Retain the allocation-free phase traversal if no child carries local
// state into the next phase and all yields are unconditional.
pub(super) fn needs_frames(b: &Block) -> bool {
    let mut prior = HashSet::new();
    for part in b.stmts.split(is_yield) {
        if part
            .iter()
            .any(|s| !matches!(s, Stmt::Expr(_) | Stmt::Let { .. } | Stmt::Return(_)))
        {
            return true;
        }
        let mut needs = false;
        crate::visit::walk_stmts(part, &mut |e| {
            needs |= await_arg(e).is_some()
                || task(e).is_some()
                || matches!(e,Expr::Assign{name,..}|Expr::Variable{name,..} if prior.contains(name));
        });
        if needs {
            return true;
        }
        for stmt in part {
            if let Stmt::Let { name, .. } = stmt {
                prior.insert(name.clone());
            }
        }
    }
    false
}
pub(super) fn collect_slots(
    b: &Block,
    live: &crate::sem::liveness::Liveness,
    slots: &mut std::collections::BTreeSet<String>,
) {
    for s in &b.stmts {
        match s {
            Stmt::Expr(Expr::Call { callee, .. }) if callee == resume::PAUSE => {
                if let Some(names) = live.before(s) {
                    slots.extend(names.iter().filter(|n| n.starts_with("lane.")).cloned());
                }
            }
            Stmt::Block(b) | Stmt::For { body: b, .. } => collect_slots(b, live, slots),
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                collect_slots(then_branch, live, slots);
                if let Some(b) = else_branch {
                    collect_slots(b, live, slots);
                }
            }
            _ => {}
        }
    }
}

// A return inside a loop terminates only this child. Guard the remainder of
// the enclosing block, including the loop step and next condition.
pub(super) fn guard_returns(b: &mut Block, slot: &str, running: &str) -> Result<bool> {
    fn guard(flag: &str, then_branch: Block) -> Stmt {
        Stmt::If {
            cond: var(flag),
            then_branch,
            else_branch: None,
        }
    }
    for i in 0..b.stmts.len() {
        let exits = match &mut b.stmts[i] {
            Stmt::Expr(Expr::Call { callee, .. })
                if slot.is_empty() && callee == "#stream.break" =>
            {
                b.stmts[i] = Stmt::Expr(Expr::Assign {
                    name: running.into(),
                    value: Box::new(Expr::Bool(false)),
                });
                true
            }
            Stmt::Return(_) if slot.is_empty() => false,

            Stmt::Return(value) => {
                let value = std::mem::replace(value, Expr::Null);
                b.stmts[i] = Stmt::Block(block(vec![
                    Stmt::Expr(Expr::Assign {
                        name: slot.into(),
                        value: Box::new(value),
                    }),
                    Stmt::Expr(Expr::Assign {
                        name: running.into(),
                        value: Box::new(Expr::Bool(false)),
                    }),
                ]));
                true
            }
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                let yes = guard_returns(then_branch, slot, running)?;
                let no = if let Some(other) = else_branch {
                    guard_returns(other, slot, running)?
                } else {
                    false
                };
                yes || no
            }
            Stmt::For {
                cond, step, body, ..
            } => {
                let exits = guard_returns(body, slot, running)?;
                if exits {
                    *cond = Some(Expr::Ternary {
                        cond: Box::new(var(running)),
                        then_expr: Box::new(Expr::Ternary {
                            cond: Box::new(cond.take().unwrap_or(Expr::Bool(true))),
                            then_expr: Box::new(Expr::Bool(true)),
                            else_expr: Box::new(Expr::Bool(false)),
                        }),
                        else_expr: Box::new(Expr::Bool(false)),
                    });
                    if let Some(step) = step.take() {
                        body.stmts
                            .push(guard(running, block(vec![Stmt::Expr(step)])));
                        body.spans.push(Default::default());
                    }
                }
                exits
            }
            Stmt::Block(body) => guard_returns(body, slot, running)?,
            Stmt::Match { .. } | Stmt::WithScope { .. } | Stmt::SetField { .. } => {
                return Err(err("この制御構造では途中の return を展開できません"));
            }
            _ => false,
        };
        if exits {
            if i + 1 < b.stmts.len() {
                let mut tail = block(b.stmts.split_off(i + 1));
                b.spans.truncate(i + 1);
                guard_returns(&mut tail, slot, running)?;
                b.stmts.push(guard(running, tail));
                b.spans.push(Default::default());
            }
            return Ok(true);
        }
    }
    Ok(false)
}
