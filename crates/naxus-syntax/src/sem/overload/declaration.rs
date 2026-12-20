use super::*;

pub(crate) fn prepare(class: &mut ClassDecl) -> Result<(), String> {
    let mut counts = HashMap::new();
    for m in &class.methods {
        *counts.entry(m.name.clone()).or_insert(0usize) += 1;
    }
    let mut seen = HashSet::new();
    for m in &class.methods {
        if counts[&m.name] < 2 {
            continue;
        }
        let types = m
            .params
            .iter()
            .map(|p| p.type_name.as_str())
            .collect::<Vec<_>>();
        if !seen.insert((&m.name, types.clone())) {
            return Err(class.locate(
                m.span,
                format!(
                    "{}.{}({}) が重複しています。引数名や戻り型だけでは区別できません",
                    class.name,
                    m.name,
                    types.join(", ")
                ),
            ));
        }
        if class.kind == DeclKind::Namespace
            || !class.type_params.is_empty()
            || crate::sem::decorators::is_decorator_definition_class(class)
            || !m.type_params.is_empty()
            || m.params.iter().any(|p| p.is_variadic)
        {
            return Err(class.locate(
                m.span,
                format!(
                    "{}.{}: オーバーロードは固定引数の実行時メソッドに対応しています",
                    class.name, m.name
                ),
            ));
        }
    }
    for (i, m) in class.methods.iter_mut().enumerate() {
        // Preserve well-known entry symbols even when the same source name
        // is also used for ordinary calls with a different signature.
        let implicit = (class.name == "App" && m.name == "run" && m.params.is_empty())
            || (m.name == crate::HTTP_HANDLE_METHOD
                && matches!(m.params.as_slice(), [p] if p.type_name == crate::HTTP_REQUEST_STRUCT));
        if !implicit && counts[&m.name] > 1 {
            m.name.push_str(&format!(".{i}"));
        }
    }
    Ok(())
}
