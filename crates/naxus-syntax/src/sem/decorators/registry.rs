//! compile-time decorator handler の登録表（公式 HTTP は `http` が登録）。

use std::collections::{HashMap, HashSet};

use super::{
    DecoratorApplication, DecoratorArtifacts, DecoratorDefinition,
};
use crate::ast::{ClassDecl, StructDecl};

pub type AccumulateFn = fn(
    &[DecoratorApplication],
    &HashMap<String, ClassDecl>,
    &HashMap<String, StructDecl>,
    &HashMap<String, DecoratorDefinition>,
    &mut DecoratorArtifacts,
) -> Result<(), String>;

struct HandlerEntry {
    names: &'static [&'static str],
    accumulate: AccumulateFn,
}

fn builtin_handlers() -> &'static [HandlerEntry] {
    const HTTP_NAMES: &[&str] = &["Get", "Post", "Controller", "HttpCompose"];
    const TX_NAMES: &[&str] = &["Transactional"];
    &[
        HandlerEntry {
            names: &["Scoped"],
            accumulate: super::scoped::accumulate_scoped,
        },
        HandlerEntry {
            names: HTTP_NAMES,
            accumulate: super::http::accumulate_http,
        },
        HandlerEntry {
            names: TX_NAMES,
            accumulate: super::transactional::accumulate_transactional,
        },
    ]
}

pub fn registered_handler_names() -> HashSet<&'static str> {
    let mut set = HashSet::new();
    for entry in builtin_handlers() {
        for name in entry.names {
            set.insert(*name);
        }
    }
    set
}

pub fn run_registered_handlers(
    applications: &[DecoratorApplication],
    classes: &HashMap<String, ClassDecl>,
    structs: &HashMap<String, StructDecl>,
    definitions: &HashMap<String, DecoratorDefinition>,
    artifacts: &mut DecoratorArtifacts,
) -> Result<(), String> {
    for entry in builtin_handlers() {
        (entry.accumulate)(applications, classes, structs, definitions, artifacts)?;
    }
    Ok(())
}