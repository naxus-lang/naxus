//! Fold calls through statically bound, immutable DI edges after checking.
//! Unknown expressions never contribute a constant or prove an edge dead.
use super::*;
use naxus_syntax::ast::{CtorParam, MethodDecl};
use std::collections::HashSet;

#[derive(Clone, Copy)]
enum Value {
    Int(i64),
    Double(f64),
}

impl Value {
    fn literal(self) -> Option<Expr> {
        match self {
            Self::Int(n) => Some(Expr::Int(n)),
            // The IR printer rounds decimal literals. Never introduce a second rounding.
            Self::Double(n)
                if n.is_finite()
                    && format_float(n).parse::<f64>().ok()?.to_bits() == n.to_bits() =>
            {
                Some(Expr::Number(n))
            }
            _ => None,
        }
    }
}

fn eval(expr: &Expr, locals: &HashMap<&str, Value>) -> Option<Value> {
    use Value::*;
    match expr {
        Expr::Int(n) => Some(Int(*n)),
        Expr::Number(n) => Some(Double(format_float(*n).parse().ok()?)),
        Expr::Variable { name, .. } => locals.get(name.as_str()).copied(),
        Expr::Binary { op, left, right } => {
            match (eval(left, locals)?, op.as_str(), eval(right, locals)?) {
                (Int(a), "+", Int(b)) => Some(Int(a.wrapping_add(b))),
                (Int(a), "-", Int(b)) => Some(Int(a.wrapping_sub(b))),
                (Int(a), "*", Int(b)) => Some(Int(a.wrapping_mul(b))),
                (Double(a), "+", Double(b)) => Some(Double(a + b)),
                (Double(a), "-", Double(b)) => Some(Double(a - b)),
                (Double(a), "*", Double(b)) => Some(Double(a * b)),
                _ => None,
            }
        }
        _ => None,
    }
}

fn constant(method: &MethodDecl) -> Option<Value> {
    if !method.params.is_empty() || !method.type_params.is_empty() {
        return None;
    }
    let (Stmt::Return(result), body) = method.body.stmts.split_last()? else {
        return None;
    };
    let mut locals = HashMap::new();
    for stmt in body {
        match stmt {
            Stmt::Let {
                name,
                type_ann: None,
                init: Some(e),
            } => {
                let v = eval(e, &locals)?;
                if locals.insert(name.as_str(), v).is_some() {
                    return None;
                }
            }
            Stmt::Expr(Expr::Assign { name, value }) => {
                let v = eval(value, &locals)?;
                *locals.get_mut(name.as_str())? = v;
            }
            _ => return None,
        }
    }
    match (eval(result, &locals)?, method.return_type_name.as_deref()) {
        (v @ Value::Int(_), Some("int")) | (v @ Value::Double(_), Some("double")) => Some(v),
        _ => None,
    }
}

type Known = HashMap<String, HashMap<String, Value>>;

struct Rewrite<'a> {
    known: &'a Known,
    deps: &'a [CtorParam],
    changed: bool,
}

impl Rewrite<'_> {
    // Return true only if the entire subtree is independent of the receiver.
    fn expr(&mut self, e: &mut Expr) -> bool {
        match e {
            Expr::MethodCall {
                receiver,
                method,
                args,
                type_args,
                ..
            } => {
                if let Expr::Field { object, field } = receiver.as_ref()
                    && matches!(**object, Expr::This)
                    && args.is_empty()
                    && type_args.is_empty()
                    && let Some(dep) = self.deps.iter().find(|p| p.name == *field)
                    && let Some(v) = self.known.get(&dep.type_name).and_then(|m| m.get(method))
                    && let Some(literal) = v.literal()
                {
                    *e = literal;
                    self.changed = true;
                    return true;
                }
                self.expr(receiver) & args.iter_mut().all(|a| self.expr(a))
            }
            Expr::Binary { left, right, .. } => self.expr(left) & self.expr(right),
            Expr::Assign { value, .. } => self.expr(value),
            Expr::Variable { .. }
            | Expr::Int(_)
            | Expr::Number(_)
            | Expr::Bool(_)
            | Expr::String(_) => true,
            _ => false,
        }
    }

    fn stmt(&mut self, stmt: &mut Stmt) -> bool {
        match stmt {
            Stmt::Let { init: Some(e), .. } | Stmt::Return(e) | Stmt::Expr(e) => self.expr(e),
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => {
                init.as_mut().is_none_or(|s| self.stmt(s))
                    && cond.as_mut().is_none_or(|e| self.expr(e))
                    && step.as_mut().is_none_or(|e| self.expr(e))
                    && body.stmts.iter_mut().all(|s| self.stmt(s))
            }
            _ => false,
        }
    }
}

pub(super) fn fold(
    di: &mut std::borrow::Cow<'_, ResolvedDi>,
    layout: &mut naxus_syntax::layout::ArenaLayout,
) {
    if di.providers.len() < 2
        || entry::enabled(di)
        || !di.extern_fns.is_empty()
        || !di.scope_providers.is_empty()
        || !di.decorator_artifacts.lifecycle.is_empty()
        || di.providers.iter().any(|n| {
            let c = &di.classes[n];
            matches!(n.as_str(), "List" | "Map" | "PgConnection" | "LegacyPg")
                || !c.instance_fields.is_empty()
                || !c.decorators.is_empty()
                || c.methods.iter().any(|m| !m.decorators.is_empty())
                || c.ctor_params.iter().any(|p| p.type_name == "native")
        })
    {
        return;
    }
    // Leave ambiguous symbols to normal codegen so pruning cannot hide a
    // diagnostic (including a user method named like a generated initializer).
    let mut symbols = HashSet::with_capacity(2 * di.providers.len());
    for n in &di.providers {
        if !symbols.insert(init_symbol(n))
            || di.classes[n]
                .methods
                .iter()
                .any(|m| !symbols.insert(method_symbol(n, &m.name)))
        {
            return;
        }
    }
    drop(symbols);
    let di = di.to_mut();
    let mut known = Known::new();
    let mut removed = false;
    // Arena slots are in topological order, including shared providers.
    for slot in &layout.slots {
        let c = di.classes.get_mut(&slot.name).unwrap();
        let mut rewrite = Rewrite {
            known: &known,
            deps: &c.ctor_params,
            changed: false,
        };
        let mut independent = true;
        let mut values = HashMap::new();
        for m in &mut c.methods {
            if !c.ctor_params.is_empty() {
                for s in &mut m.body.stmts {
                    independent &= rewrite.stmt(s);
                }
            }
            if let Some(v) = constant(m) {
                values.insert(m.name.clone(), v);
            }
        }
        if independent && rewrite.changed {
            c.ctor_params.clear();
            removed = true;
        }
        if !values.is_empty() {
            known.insert(c.name.clone(), values);
        }
    }
    if !removed {
        return;
    }
    let mut live = HashSet::from([di.entry_class.as_str()]);
    for slot in layout.slots.iter().rev() {
        if live.contains(slot.name.as_str()) {
            live.extend(
                di.classes[&slot.name]
                    .ctor_params
                    .iter()
                    .map(|p| p.type_name.as_str()),
            );
        }
    }
    di.providers.retain(|n| live.contains(n.as_str()));
    // Keep the original allocation size, offsets and OOM path.
    layout.slots.retain(|s| live.contains(s.name.as_str()));
}

#[cfg(test)]
#[path = "constants.test.rs"]
mod tests;
