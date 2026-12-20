use super::*;

/// 生成入口からの到達性に関係なく、import された宣言の辺を検査する。
pub(super) fn validate_scope_dependencies(
    classes: &HashMap<String, ClassDecl>,
    scopes: &HashMap<String, String>,
    server: Option<&str>,
) -> Result<(), String> {
    if scopes.is_empty() {
        return Ok(());
    }
    if let Some(scope) = scopes.get(ENTRY_CLASS) {
        return Err(format!(
            "class {ENTRY_CLASS} はアプリ共有です。@Scoped({scope}) は指定できません"
        ));
    }
    // Only violations participate in ordering. The success path never sorts
    // the classes or allocates diagnostic strings.
    let first = classes
        .values()
        .filter(|c| !crate::sem::decorators::is_decorator_definition_class(c))
        .filter_map(|class| {
            let owner_scope = scopes.get(&class.name);
            class.ctor_params.iter().find_map(|param| {
                let dep_scope = scopes.get(&param.type_name)?;
                let server_scope = server == Some(class.name.as_str())
                    && matches!(
                        dep_scope.as_str(),
                        "HttpRequestScope" | "HttpConnectionScope"
                    );
                if owner_scope == Some(dep_scope) || server_scope {
                    return None;
                }
                Some((class, param, owner_scope, dep_scope))
            })
        })
        .min_by_key(|(class, param, _, _)| {
            let span = param.span.unwrap_or_default();
            (&class.source, span.line, span.column, &class.name)
        });
    if let Some((class, param, owner_scope, dep_scope)) = first {
        let owner_scope = owner_scope.map(String::as_str).unwrap_or("アプリ共有");
        return Err(class.locate(param.span, format!(
            "DI スコープ違反: {} ({owner_scope}) → {} ({dep_scope})。コンストラクタ引数 `{}` は同じスコープまたは親のインスタンスだけを保持できます",
            class.name, param.type_name, param.name
        )));
    }
    Ok(())
}

/// `App` から ctor で辿れるクラス名（`App` 含む）。
pub(super) fn closure_from_entry(
    entry: &str,
    classes: &HashMap<String, ClassDecl>,
) -> Result<Vec<String>, String> {
    let mut stack = Vec::new();
    let mut done = HashSet::new();
    let mut order = Vec::new();

    visit(entry, classes, &mut stack, &mut done, &mut order)?;
    Ok(order)
}

fn visit(
    name: &str,
    classes: &HashMap<String, ClassDecl>,
    stack: &mut Vec<String>,
    done: &mut HashSet<String>,
    order: &mut Vec<String>,
) -> Result<(), String> {
    if done.contains(name) {
        return Ok(());
    }
    if let Some(pos) = stack.iter().position(|s| s == name) {
        let mut cycle: Vec<String> = stack[pos..].to_vec();
        cycle.push(name.to_string());
        return Err(format!("DI グラフに循環があります: {}", cycle.join(" → ")));
    }
    stack.push(name.to_string());
    let class = classes
        .get(name)
        .ok_or_else(|| format!("クラスが見つかりません: {name}"))?;
    for dep in &class.ctor_params {
        if dep.type_name == crate::sem::types::PRIMITIVE_NATIVE {
            continue;
        }
        if !classes.contains_key(&dep.type_name) {
            let stem = class_to_kebab_stem(&dep.type_name);
            return Err(format!(
                "class {name}: コンストラクタの型 {ty} が見つかりません（`import {{ {ty} }} from './{stem}.nx';` を確認してください）",
                ty = dep.type_name
            ));
        }
        visit(&dep.type_name, classes, stack, done, order)?;
    }
    stack.pop();
    done.insert(name.to_string());
    order.push(name.to_string());
    Ok(())
}

pub fn provider_order(
    providers: &[String],
    classes: &HashMap<String, ClassDecl>,
) -> Result<Vec<String>, String> {
    let set: HashSet<_> = providers.iter().cloned().collect();
    let mut stack = Vec::new();
    let mut done = HashSet::new();
    let mut order = Vec::new();

    fn visit_prov(
        name: &str,
        classes: &HashMap<String, ClassDecl>,
        set: &HashSet<String>,
        stack: &mut Vec<String>,
        done: &mut HashSet<String>,
        order: &mut Vec<String>,
    ) -> Result<(), String> {
        if done.contains(name) {
            return Ok(());
        }
        if let Some(pos) = stack.iter().position(|s| s == name) {
            let mut cycle: Vec<String> = stack[pos..].to_vec();
            cycle.push(name.to_string());
            return Err(format!("DI グラフに循環があります: {}", cycle.join(" → ")));
        }
        stack.push(name.to_string());
        let class = classes
            .get(name)
            .ok_or_else(|| format!("クラスが見つかりません: {name}"))?;
        for dep in &class.ctor_params {
            if set.contains(&dep.type_name) {
                visit_prov(&dep.type_name, classes, set, stack, done, order)?;
            }
        }
        stack.pop();
        done.insert(name.to_string());
        order.push(name.to_string());
        Ok(())
    }

    for p in providers {
        visit_prov(p, classes, &set, &mut stack, &mut done, &mut order)?;
    }
    Ok(order)
}

pub(super) fn topo_sort_providers(
    providers: &[String],
    classes: &HashMap<String, ClassDecl>,
) -> Result<(), String> {
    provider_order(providers, classes).map(|_| ())
}
