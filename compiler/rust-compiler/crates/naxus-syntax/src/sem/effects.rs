// Source-level diagnostics for the editor. Lowering additionally checks generated edges.
use crate::ast::Decorator;
use crate::{
    Diagnostic,
    ast::{ClassDecl, Expr, MethodDecl},
    di::ResolvedDi,
    visit::walk_stmts,
};
use std::collections::{HashMap, HashSet};

const EFFECTS: [&str; 3] = ["os", "heap", "runtime"];
type Contracts = HashMap<(String, String), Vec<String>>;

fn take(attrs: &mut Vec<Decorator>) -> Result<Option<Vec<String>>, String> {
    let Some(pos) = attrs.iter().position(|d| d.name == "Requires") else {
        return Ok(None);
    };
    let decl = attrs.remove(pos);
    if !decl.paren || attrs.iter().any(|d| d.name == "Requires") {
        return Err("@Requires() must appear once with parentheses".into());
    }
    let mut result = Vec::new();
    for arg in decl.args {
        let Expr::String(name) = arg else {
            return Err("@Requires() expects string literals".into());
        };
        if !EFFECTS.contains(&name.as_str()) || result.contains(&name) {
            return Err(format!(
                "@Requires() invalid or duplicate dependency: {name}"
            ));
        }
        result.push(name);
    }
    Ok(Some(result))
}

// Resolve once per method, after overload names have been assigned.
// Absence permits inference, whereas an empty declaration forbids all three.
pub(super) fn extract(classes: &mut HashMap<String, ClassDecl>) -> Result<Contracts, String> {
    let mut result = Contracts::new();
    for c in classes.values_mut() {
        let parent = take(&mut c.decorators)?;
        for method in &mut c.methods {
            let Some(deps) = take(&mut method.decorators)?.or_else(|| parent.clone()) else {
                continue;
            };
            if let Some(limit) = &parent
                && deps.iter().any(|d| !limit.contains(d))
            {
                return Err(format!(
                    "@Requires() {}.{} exceeds class contract",
                    c.name, method.name
                ));
            }
            result.insert((c.name.clone(), method.name.clone()), deps);
        }
    }
    Ok(result)
}

pub(super) fn check(di: &ResolvedDi) -> Result<(), Diagnostic> {
    let contracts = &di.decorator_artifacts.requirements;
    for ((owner, name), deps) in contracts {
        let class = &di.classes[owner];
        let Some(m) = class.methods.iter().find(|m| &m.name == name) else {
            continue;
        };
        for effect in EFFECTS {
            if !deps.iter().any(|dep| dep == effect)
                && let Some(path) = violation(di, class, m, effect, &mut HashSet::new())
            {
                return Err(Diagnostic::new(format!(
                    "@Requires() の依存制約違反 ({effect}): {path}"
                ))
                .located(class, m.span));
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
                    let key = (target.name.clone(), next.name.clone());
                    if let Some(contract) = di.decorator_artifacts.requirements.get(&key) {
                        if contract.iter().any(|dep| dep == effect) {
                            bad = Some(format!("{}.{} requires {effect}", target.name, next.name));
                        }
                    } else {
                        bad = violation(di, target, next, effect, seen);
                    }
                }
            }
            _ => {}
        }
    });
    bad.map(|reason| format!("{}.{} → {reason}", c.name, m.name))
}
