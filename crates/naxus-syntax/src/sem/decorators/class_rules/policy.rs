use super::Classes;
use crate::ast::{ClassDecl, SourceSpan};
use crate::sem::decorators::DecoratorArtifacts;
use std::collections::{BTreeMap, HashMap, HashSet, VecDeque};

#[derive(Default)]
pub(crate) struct Policies {
    pub(crate) used: HashSet<(String, String)>,
    pub(super) tags: HashMap<String, HashSet<String>>,
    pub(super) rules: BTreeMap<String, Rules>,
}

#[derive(Default)]
pub(super) struct Rules {
    pub allow: Vec<(Vec<String>, bool)>,
    pub forbid: Vec<String>,
    pub require: Vec<String>,
    pub groups: HashMap<String, String>,
}

type Edge = (String, Option<SourceSpan>);

impl Policies {
    pub(super) fn tagged(&self, c: &ClassDecl, tag: &str) -> bool {
        c.decorators.iter().any(|d| d.name == tag)
            || self
                .tags
                .get(&c.name)
                .is_some_and(|tags| tags.contains(tag))
    }

    pub(crate) fn check(
        &self,
        classes: &Classes,
        artifacts: &DecoratorArtifacts,
        resolve: fn(&ClassDecl) -> Result<Vec<Edge>, String>,
    ) -> Result<(), String> {
        if self.rules.is_empty() {
            return Ok(());
        }
        let mut edges = HashMap::new();
        for c in classes.values().filter(|c| super::provider(c)) {
            let mut deps: Vec<Edge> = c
                .ctor_params
                .iter()
                .filter(|p| p.type_name != "native")
                .map(|p| (p.type_name.clone(), p.span))
                .collect();
            if self.rules.contains_key(&c.name) {
                deps.extend(resolve(c)?);
            }
            edges.insert(c.name.clone(), deps);
        }
        for (name, rules) in &self.rules {
            let c = &classes[name];
            let deps = &edges[name];
            let matches = |dep: &str, tag: &str| {
                dep == tag || classes.get(dep).is_some_and(|d| self.tagged(d, tag))
            };
            for required in &rules.require {
                if !c
                    .ctor_params
                    .iter()
                    .any(|p| matches(&p.type_name, required))
                {
                    return Err(c.locate(
                        c.decorators.first().and_then(|d| d.span),
                        format!("DI 依存制約: {name} には {required} が必要です"),
                    ));
                }
            }
            for (dep, span) in deps {
                if let Some(tag) = rules.forbid.iter().find(|tag| matches(dep, tag)) {
                    let path = path_to(name, &edges);
                    return Err(c.locate(
                        *span,
                        format!(
                            "DI 依存制約違反: {path} → {dep}。{name} は {tag} に依存できません"
                        ),
                    ));
                }
                for (allowed, allow_hooks) in &rules.allow {
                    if *allow_hooks
                        && artifacts.entries.iter().any(|((owner, _), layers)| {
                            owner == name && layers.iter().any(|l| l.provider == *dep)
                        })
                    {
                        continue;
                    }
                    if !allowed.iter().any(|tag| matches(dep, tag)) {
                        let path = path_to(name, &edges);
                        return Err(c.locate(
                            *span,
                            format!(
                                "DI 依存制約違反: {path} → {dep}。{name} の許可先: {}",
                                allowed.join(", ")
                            ),
                        ));
                    }
                }
            }
        }
        Ok(())
    }
}

// Build a shortest diagnostic path only on failure, including generated edges.
fn path_to(name: &str, edges: &HashMap<String, Vec<Edge>>) -> String {
    let mut queue = VecDeque::from(["App"]);
    let mut parent = HashMap::from([("App", "")]);
    while let Some(c) = queue.pop_front() {
        if c == name {
            break;
        }
        for (dep, _) in edges.get(c).into_iter().flatten() {
            if !parent.contains_key(dep.as_str()) {
                parent.insert(dep.as_str(), c);
                queue.push_back(dep.as_str());
            }
        }
    }
    let mut path = vec![name];
    while let Some(&prev) = parent.get(*path.last().unwrap()) {
        if prev.is_empty() {
            break;
        }
        path.push(prev);
    }
    path.reverse();
    path.join(" → ")
}
