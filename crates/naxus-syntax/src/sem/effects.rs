// Source-level diagnostics for the editor. Lowering additionally checks generated edges.
use crate::{
    Diagnostic,
    ast::{ClassDecl, Expr, MethodDecl},
    di::ResolvedDi,
    visit::walk_stmts,
};
use std::collections::HashSet;

pub(super) fn check(di: &ResolvedDi) -> Result<(), Diagnostic> {
    let restrictions = &di.decorator_artifacts.restrictions;
    if restrictions.is_empty() {
        return Ok(());
    }
    for class in di.classes.values() {
        for m in &class.methods {
            for d in class.decorators.iter().chain(&m.decorators) {
                if let Some(effect) = restrictions.get(&d.name) {
                    if let Some(path) = violation(di, class, m, effect, &mut HashSet::new()) {
                        return Err(Diagnostic::new(format!(
                            "@{}() の依存制約違反: {path}",
                            d.name
                        ))
                        .located(class, m.span));
                    }
                }
            }
        }
    }
    Ok(())
}
fn violation(
    di: &ResolvedDi,
    c: &ClassDecl,
    m: &MethodDecl,
    effect: &str,
    seen: &mut HashSet<(String, String)>,
) -> Option<String> {
    if !seen.insert((c.name.clone(), m.name.clone())) {
        return None;
    }
    let mut bad = None;
    walk_stmts(&m.body.stmts, &mut |e| {
        if bad.is_some() {
            return;
        }
        match e {
            Expr::Call { callee, .. }
                if callee.starts_with("#rx:bind:") || callee.starts_with("#rx:emit:") =>
            {
                bad = Some("Provider の購読".into())
            }
            Expr::Call { callee, .. } if callee.starts_with("#event:") => {
                bad = Some("非同期イベント".into())
            }

            Expr::Call { callee, .. }
                if callee.starts_with("#parallel:")
                    && !matches!(
                        di.parallel[super::parallel::id(callee)].kind,
                        super::parallel::Kind::Atomic(..)
                    ) =>
            {
                bad = Some("Thread/Mutex/Parallel/Channel".into())
            }
            Expr::New {
                type_name,
                region: None,
                ..
            } if effect != "os" && matches!(type_name.as_str(), "List" | "Map") => {
                bad = Some(format!("new {type_name}"))
            }
            Expr::MethodCall {
                receiver, method, ..
            } => {
                let target = match receiver.as_ref() {
                    Expr::This => Some(c),
                    Expr::Field { object, field } if matches!(object.as_ref(), Expr::This) => c
                        .ctor_params
                        .iter()
                        .find(|a| a.name == *field)
                        .and_then(|a| di.classes.get(&a.type_name)),
                    Expr::Variable { name, .. } if matches!(name.as_str(), "console" | "Http") => {
                        bad = Some(format!("{name}.{method}"));
                        None
                    }
                    _ => None,
                };
                if let Some(target) = target
                    && let Some(next) = target.methods.iter().find(|x| x.name == *method)
                {
                    bad = violation(di, target, next, effect, seen);
                }
            }
            _ => {}
        }
    });
    bad.map(|reason| format!("{}.{} → {reason}", c.name, m.name))
}
