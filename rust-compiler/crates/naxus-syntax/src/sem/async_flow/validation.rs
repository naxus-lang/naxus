use super::*;

// Check the direct DI call graph while async declarations and Task.run are
// still visible. A synchronous helper cannot reenter an active executor.
pub(super) fn validate_calls(di: &ResolvedDi) -> Result<()> {
    fn visit<'a>(
        di: &'a ResolvedDi,
        c: &'a ClassDecl,
        m: &'a MethodDecl,
        active: &mut HashSet<(&'a str, &'a str)>,
        done: &mut HashSet<(&'a str, &'a str)>,
    ) -> Result<()> {
        let key = (c.name.as_str(), m.name.as_str());
        if done.contains(&key) {
            return Ok(());
        }
        if !active.insert(key) {
            if m.is_async {
                return Err(err("非同期再帰には対応していません").located(c, m.span));
            }
            return Ok(());
        }
        let mut error = None;
        crate::visit::walk_stmts(&m.body.stmts, &mut |e| {
            if error.is_some() {
                return;
            }
            if matches!(task(e), Some(("run", _))) {
                error = Some(err("async 実行中は Task.run に再入できません").located(c, m.span));
                return;
            }
            let Expr::MethodCall {
                receiver, method, ..
            } = e
            else {
                return;
            };
            let target = match &**receiver {
                Expr::This => Some(c),
                Expr::Field { object, field } if matches!(**object, Expr::This) => c
                    .ctor_params
                    .iter()
                    .find(|p| p.name == *field)
                    .and_then(|p| di.classes.get(&p.type_name)),
                _ => None,
            };
            if let Some(t) = target
                && let Some(next) = t.methods.iter().find(|n| n.name == *method)
            {
                error = visit(di, t, next, active, done).err();
            }
        });
        active.remove(&key);
        done.insert(key);
        if let Some(e) = error {
            return Err(e);
        }
        Ok(())
    }
    let mut done = HashSet::new();
    for c in di.classes.values() {
        for m in c.methods.iter().filter(|m| m.is_async) {
            visit(di, c, m, &mut HashSet::new(), &mut done)?
        }
    }
    Ok(())
}

// Follow constructor injection by provider type. A job may reach the same
// provider more than once, so merge its accesses before comparing siblings.
pub(super) fn provider_access(
    di: &ResolvedDi,
    c: &ClassDecl,
    stmts: &[Stmt],
    seen: &mut HashSet<(String, String)>,
    access: &mut HashMap<String, bool>,
) {
    fn writes(s: &Stmt) -> bool {
        match s {
            Stmt::SetField { .. } | Stmt::WithScope { .. } => true,
            Stmt::Block(b) | Stmt::For { body: b, .. } => b.stmts.iter().any(writes),
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => std::iter::once(then_branch)
                .chain(else_branch)
                .any(|b| b.stmts.iter().any(writes)),
            Stmt::Match { arms, .. } => arms.iter().any(|a| a.body.stmts.iter().any(writes)),
            _ => false,
        }
    }
    if stmts.iter().any(writes) {
        access.insert(c.name.clone(), true);
    }
    let injected = |name: &str| {
        c.ctor_params
            .iter()
            .find(|p| p.name == name)
            .map(|p| &p.type_name)
    };
    crate::visit::walk_stmts(stmts, &mut |e| {
        if let Expr::Field { object, field } = e
            && matches!(**object, Expr::This)
            && injected(field).is_none()
        {
            access.entry(c.name.clone()).or_insert(false);
        }
        let Expr::MethodCall {
            receiver, method, ..
        } = e
        else {
            return;
        };
        let target = match &**receiver {
            Expr::This => c,
            Expr::Field { object, field } if matches!(**object, Expr::This) => {
                let name = injected(field).unwrap_or(&c.name);
                let Some(t) = di.classes.get(name).filter(|_| injected(field).is_some()) else {
                    access.insert(name.clone(), true);
                    return;
                };
                t
            }
            _ => return,
        };
        if !seen.insert((target.name.clone(), method.clone())) {
            return;
        }
        if let Some(m) = target.methods.iter().find(|m| m.name == *method) {
            if let Some(layers) = di
                .decorator_artifacts
                .method_hooks
                .get(&(target.name.clone(), method.clone()))
            {
                for l in layers {
                    for e in l.before.iter().chain(&l.after).chain(&l.error) {
                        provider_access(di, target, &[Stmt::Expr(e.clone())], seen, access);
                    }
                }
            }
            provider_access(di, target, &m.body.stmts, seen, access);
        } else {
            access.insert(target.name.clone(), true);
        }
    });
}
