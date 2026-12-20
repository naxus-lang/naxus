//! Direct AOT partitioning. Each provider is emitted once into its owning
//! module, including any internal interceptor bodies and its literal pool.
use std::collections::{BTreeSet, HashMap};

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub enum Partition {
    #[default]
    Hash,
    Di,
    Calls,
}

#[derive(Default)]
pub(crate) struct Unit {
    pub body: String,
    pub literals: Vec<String>,
}

pub(crate) fn provider(name: &str, count: usize) -> usize {
    if count == 1 {
        return 0;
    }
    // FNV-1a keeps assignment independent of provider order and process seeds.
    let hash = name.bytes().fold(2166136261u32, |h, b| {
        (h ^ u32::from(b)).wrapping_mul(16777619)
    });
    1 + hash as usize % (count - 1)
}

// Naxus emits unquoted function symbols and single-line definition headers.
// Carry the exact ABI (including hidden state and return slots) across units.
pub(crate) fn symbols(body: &str) -> impl Iterator<Item = &str> {
    body.split('@').skip(1).map(|part| {
        part.split(|c: char| !(c.is_alphanumeric() || matches!(c, '_' | '.' | '$' | '-')))
            .next()
            .unwrap_or_default()
    })
}

pub(crate) fn finish(header: &str, units: Vec<Unit>) -> Result<Vec<String>, String> {
    let mut definitions = HashMap::new();
    for (index, unit) in units.iter().enumerate() {
        for line in unit.body.lines() {
            let Some(signature) = line.strip_prefix("define ") else {
                continue;
            };
            let signature = signature
                .trim_end()
                .strip_suffix('{')
                .ok_or_else(|| format!("分割できない関数定義: {line}"))?
                .trim_end();
            let name = symbols(signature)
                .next()
                .ok_or_else(|| format!("関数名がありません: {line}"))?;
            if definitions.insert(name, (index, signature)).is_some() {
                return Err(format!("関数定義が重複しています: {name}"));
            }
        }
    }
    let mut imports = vec![BTreeSet::new(); units.len()];
    let mut exports = BTreeSet::new();
    for (index, unit) in units.iter().enumerate() {
        for name in symbols(&unit.body) {
            if let Some(&(owner, signature)) = definitions.get(name)
                && owner != index
            {
                imports[index].insert(signature);
                if signature.starts_with("internal ") {
                    exports.insert(name);
                }
            }
        }
    }
    let mut result = Vec::with_capacity(units.len());
    for (unit, declarations) in units.iter().zip(imports) {
        let mut out = String::with_capacity(header.len() + unit.body.len());
        let referenced: std::collections::HashSet<_> = symbols(&unit.body).collect();
        for line in header.lines() {
            if !line.starts_with("declare ") || symbols(line).any(|s| referenced.contains(s)) {
                out.push_str(line);
                out.push('\n');
            }
        }
        for signature in declarations {
            out.push_str("declare ");
            out.push_str(signature.strip_prefix("internal ").unwrap_or(signature));
            out.push('\n');
        }
        for line in unit.body.split_inclusive('\n') {
            if let Some(rest) = line.strip_prefix("define internal ")
                && symbols(rest)
                    .next()
                    .is_some_and(|name| exports.contains(name))
            {
                out.push_str("define hidden ");
                out.push_str(rest);
            } else {
                out.push_str(line);
            }
        }

        result.push(out);
    }
    Ok(result)
}

// Experimental bounded grouping. Visit a caller before its dependencies.
// Keep the largest group within ceil(provider count / non-bootstrap units).
pub(crate) fn group<'a>(
    di: &'a naxus_syntax::di::ResolvedDi,
    count: usize,
    mode: Partition,
) -> HashMap<&'a str, usize> {
    use naxus_syntax::ast::Expr;
    use std::collections::HashSet;
    let mut owners = HashMap::new();
    if count < 2 || mode == Partition::Hash {
        return owners;
    }
    let names: Vec<&str> = super::super::emitted_providers(di)
        .map(String::as_str)
        .filter(|name| *name != "Map" && *name != di.entry_class)
        .collect();
    let eligible: HashSet<_> = names.iter().copied().collect();
    let capacity = names.len().div_ceil(count - 1).max(1);
    let mut stack = names;
    stack.push(&di.entry_class);
    while let Some(name) = stack.pop() {
        if name != di.entry_class {
            if owners.contains_key(name) {
                continue;
            }
            owners.insert(name, 1 + owners.len() / capacity);
        }
        let class = &di.classes[name];
        let mut weights = HashMap::<String, usize>::new();
        if mode == Partition::Calls {
            for method in &class.methods {
                naxus_syntax::visit::walk_stmts(&method.body.stmts, &mut |expr| {
                    if let Expr::MethodCall { receiver, .. } = expr
                        && let Expr::Field { object, field } = receiver.as_ref()
                        && matches!(object.as_ref(), Expr::This)
                    {
                        *weights.entry(field.clone()).or_default() += 1;
                    }
                });
            }
        }
        let mut deps: Vec<_> = class
            .ctor_params
            .iter()
            .filter(|p| eligible.contains(p.type_name.as_str()))
            .collect();
        // Stable sort retains constructor order for ties.
        deps.sort_by_key(|p| std::cmp::Reverse(weights.get(&p.name).copied().unwrap_or(0)));
        stack.extend(deps.into_iter().rev().map(|p| p.type_name.as_str()));
    }
    owners
}
