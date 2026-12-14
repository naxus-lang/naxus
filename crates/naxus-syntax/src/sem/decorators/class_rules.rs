//! Compile class decorators against source declarations. Commit generated
//! members together, before assigning overload keys or planning DI.
mod eval;
mod policy;

use super::{DecoratorDefinition, is_decorator_definition_class, validate_application_args};
use crate::ast::{ClassDecl, DeclKind, Decorator, StructDecl};
pub(crate) use policy::Policies;
use std::collections::{BTreeMap, HashMap, HashSet};

type Classes = HashMap<String, ClassDecl>;
type Imports = HashMap<String, Vec<String>>;

fn rule(c: &ClassDecl) -> Option<&crate::ast::MethodDecl> {
    c.methods.iter().find(|m| {
        m.name == "compose" && m.params.first().is_some_and(|p| p.type_name == "ClassRef")
    })
}

fn provider(c: &ClassDecl) -> bool {
    c.kind == DeclKind::Class && !is_decorator_definition_class(c)
}

fn ancestors(
    name: &str,
    classes: &Classes,
    stack: &mut Vec<String>,
    cache: &mut HashMap<String, Vec<String>>,
) -> Result<Vec<String>, String> {
    if let Some(done) = cache.get(name) {
        return Ok(done.clone());
    }
    let c = &classes[name];
    if stack.iter().any(|s| s == name) {
        return Err(c.locate(
            c.decorators.first().and_then(|d| d.span),
            format!("デコレータ合成の循環: {} → {name}", stack.join(" → ")),
        ));
    }
    if c.decorators.len() > 1
        && c.methods
            .iter()
            .any(|m| m.name == "describe" || (m.name == "compose" && rule(c).is_none()))
    {
        return Err(c.locate(
            c.decorators[0].span,
            format!("@{name} は ClassRef 制約とだけ合成できます"),
        ));
    }
    stack.push(name.to_string());
    let mut inherited = vec![];
    for d in c.decorators.iter().filter(|d| d.name != "decorator") {
        let Some(parent) = classes
            .get(&d.name)
            .filter(|p| is_decorator_definition_class(p))
        else {
            return Err(c.locate(
                d.span,
                format!("@{} はデコレータ定義ではありません", d.name),
            ));
        };
        if !d.paren
            || !d.args.is_empty()
            || !parent.ctor_params.is_empty()
            || parent
                .methods
                .iter()
                .any(|m| m.name == "describe" || (m.name == "compose" && rule(parent).is_none()))
            || (rule(parent).is_none() && parent.decorators.len() == 1)
        {
            return Err(c.locate(
                d.span,
                format!(
                    "@{}: 合成できるのは引数なしの ClassRef 制約だけです",
                    d.name
                ),
            ));
        }
        if let Some(m) = rule(parent) {
            for stmt in &m.body.stmts {
                if !matches!(stmt,crate::ast::Stmt::Expr(crate::ast::Expr::MethodCall{receiver,method,..})
                    if matches!(receiver.as_ref(),crate::ast::Expr::Variable{name,..} if *name==m.params[0].name)
                     && matches!(method.as_str(),"allowDependencies"|"forbidDependencies"|"requireDependency"|"exclusive"))
                {
                    return Err(c.locate(
                        d.span,
                        format!("@{}: 継承できるのは依存制約だけです", d.name),
                    ));
                }
            }
        }
        for tag in ancestors(&d.name, classes, stack, cache)? {
            if !inherited.contains(&tag) {
                inherited.push(tag);
            }
        }
    }
    stack.pop();
    inherited.push(name.to_string());
    cache.insert(name.to_string(), inherited.clone());
    Ok(inherited)
}

pub(crate) fn expand(
    classes: &mut Classes,
    structs: &HashMap<String, StructDecl>,
    imports: &Imports,
    defs: &HashMap<String, DecoratorDefinition>,
) -> Result<Policies, String> {
    let mut cache = HashMap::new();
    let mut names = defs.keys().collect::<Vec<_>>();
    names.sort();
    for name in names {
        ancestors(name, classes, &mut vec![], &mut cache)?;
    }
    let mut policies = Policies::default();
    let mut applications = BTreeMap::<String, Vec<Decorator>>::new();
    for c in classes.values().filter(|c| provider(c)) {
        let mut seen = HashSet::new();
        for d in &c.decorators {
            let Some(tags) = cache.get(&d.name) else {
                continue;
            };
            if tags.len() == 1 && rule(&classes[&d.name]).is_none() {
                continue;
            }
            validate_application_args(d, &defs[&d.name], classes)
                .map_err(|e| c.locate(d.span, e))?;
            if !d.args.is_empty() && seen.contains(&d.name) {
                return Err(c.locate(
                    d.span,
                    format!("@{}: 引数付きのクラス規則を重複して指定できません", d.name),
                ));
            }
            for tag in tags {
                if seen.insert(tag.clone()) {
                    policies
                        .tags
                        .entry(c.name.clone())
                        .or_default()
                        .insert(tag.clone());
                    applications
                        .entry(c.name.clone())
                        .or_default()
                        .push(Decorator {
                            name: tag.clone(),
                            span: d.span,
                            paren: true,
                            args: if *tag == d.name {
                                d.args.clone()
                            } else {
                                vec![]
                            },
                        });
                }
            }
        }
    }
    let mut changes = Vec::new();
    for (name, apps) in applications {
        let mut target = classes[&name].clone();
        for d in apps {
            let Some(method) = rule(&classes[&d.name]) else {
                continue;
            };
            let mut cx = eval::Context {
                classes,
                structs,
                imports,
                policies: &mut policies,
                target: &mut target,
                definition: &classes[&d.name],
                args: &d.args,
                argument: &method.params[0].name,
                tag: &d.name,
                span: d.span,
                locals: HashMap::new(),
            };
            cx.run(&method.body)
                .map_err(|e| classes[&name].locate(d.span, format!("@{} → {name}: {e}", d.name)))?;
        }
        changes.push(target);
    }
    for c in changes {
        classes.insert(c.name.clone(), c);
    }
    Ok(policies)
}
