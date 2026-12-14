//! Direct AOT partitioning. Each provider is emitted once into its owning
//! module, including any internal interceptor bodies and its literal pool.
use std::collections::{BTreeSet, HashMap};

#[derive(Default)]
pub(super) struct Unit {
    pub body: String,
    pub literals: Vec<String>,
}

pub(super) fn provider(name: &str, count: usize) -> usize {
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
fn symbols(body: &str) -> impl Iterator<Item = &str> {
    body.split('@').skip(1).map(|part| {
        part.split(|c: char| !(c.is_alphanumeric() || matches!(c, '_' | '.' | '$' | '-')))
            .next()
            .unwrap_or_default()
    })
}

pub(super) fn finish(header: &str, units: Vec<Unit>) -> Result<Vec<String>, String> {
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
        out.push_str(header);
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
        super::emit_string_literals(&mut out, &unit.literals);
        result.push(out);
    }
    Ok(result)
}
