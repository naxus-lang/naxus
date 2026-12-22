//! Only successful overload selections from this analysis. A source position
//! may be shared by multiple instantiations or inlined async bodies.
use crate::ValType;
use std::collections::HashMap;

struct Selection {
    args: Vec<ValType>,
    symbol: String,
}

#[derive(Default)]
pub struct ResolvedCalls {
    classes: HashMap<String, HashMap<String, Vec<Selection>>>,
}

impl ResolvedCalls {
    pub(super) fn record(&mut self, owner: &str, name: &str, args: Vec<ValType>, symbol: &str) {
        if let Some(existing) = self.lookup(owner, name, &args) {
            debug_assert_eq!(existing, symbol);
            return;
        }
        self.classes
            .entry(owner.into())
            .or_default()
            .entry(name.into())
            .or_default()
            .push(Selection {
                args,
                symbol: symbol.into(),
            });
    }

    pub fn lookup(&self, owner: &str, name: &str, args: &[ValType]) -> Option<&str> {
        let choices = self.classes.get(owner)?.get(name)?;
        choices
            .iter()
            .find(|c| c.args == args)
            .map(|c| c.symbol.as_str())
    }
}
