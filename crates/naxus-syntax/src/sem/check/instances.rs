use super::*;

type Pending = std::collections::VecDeque<(Instance, Vec<Instance>, Diagnostic)>;

pub(super) fn check_instances(
    di: &mut ResolvedDi,
    mut pending: Pending,
    overloads: &mut ResolvedCalls,
) -> Result<Vec<(String, MethodDecl)>, Diagnostic> {
    let mut edges: HashMap<Instance, Vec<(Instance, Diagnostic)>> = HashMap::new();
    let mut reached = HashSet::new();
    let mut generated = Vec::new();
    while let Some((key, mut path, site)) = pending.pop_front() {
        if path.iter().any(|ancestor| {
            ancestor.owner == key.owner && ancestor.method == key.method && ancestor != &key
        }) {
            path.push(key);
            return Err(Diagnostic {
                message: format!(
                    "型引数を変更する再帰はできません: {}",
                    path.iter()
                        .map(Instance::label)
                        .collect::<Vec<_>>()
                        .join(" → ")
                ),
                ..site
            });
        }
        // Two entry points may reach the same concrete method. Reuse its
        // checked edges but test recursion for each newly reachable ancestor.
        let mut new_path = false;
        for ancestor in &path {
            new_path |= reached.insert((ancestor.clone(), key.clone()));
        }
        if let Some(calls) = edges.get(&key) {
            if !new_path || path.contains(&key) {
                continue;
            }
            path.push(key);
            for (next, site) in calls {
                pending.push_back((next.clone(), path.clone(), site.clone()));
            }
            continue;
        }
        let class = di.classes[&key.owner].clone();
        let mut method = key.instantiate(di).map_err(|d| Diagnostic {
            message: format!("{}: {}", key.label(), d.message),
            ..site.clone()
        })?;
        if let Some(hooks) = di
            .decorator_artifacts
            .method_hooks
            .get(&(class.name.clone(), key.method.clone()))
            .cloned()
        {
            di.decorator_artifacts
                .method_hooks
                .insert((class.name.clone(), method.name.clone()), hooks);
        }
        let uses = methods::check_method(di, &class, &method, &key.label(), overloads).map_err(
            |mut d| {
                let location = site
                    .file
                    .as_ref()
                    .map(|f| f.display().to_string())
                    .unwrap_or_default();
                d.message = format!(
                    "{} — {} の呼び出し元 {}:{}:{}",
                    d.message,
                    key.label(),
                    location,
                    site.line.unwrap_or(0),
                    site.column.unwrap_or(0)
                );
                d
            },
        )?;
        path.push(key.clone());
        let mut calls = Vec::new();
        for (span, next) in uses.calls() {
            let site = Diagnostic::new("").located(&class, Some(span));
            pending.push_back((next.clone(), path.clone(), site.clone()));
            calls.push((next.clone(), site));
        }
        edges.insert(key, calls);
        uses.apply(&mut method);
        generated.push((class.name, method));
    }
    Ok(generated)
}
