use super::*;

pub(super) fn validate(di: &ResolvedDi) -> Result<(), Diagnostic> {
    let artifacts = &di.decorator_artifacts;
    let mut hooks = artifacts
        .entries
        .iter()
        .map(|(key, layers)| (key, layers, true))
        .chain(
            artifacts
                .method_hooks
                .iter()
                .map(|(key, layers)| (key, layers, false)),
        )
        .collect::<Vec<_>>();
    hooks.sort_by_key(|(key, _, _)| *key);
    for ((class, method), layers, entry) in hooks {
        let template = !entry
            && di.classes[class]
                .methods
                .iter()
                .any(|m| m.name == *method && !m.type_params.is_empty());
        // The HTTP call checks the handler signature. A helper called "handle"
        // that is never passed to Http.serve is not a dispatch boundary.
        if entry
            && method == crate::HTTP_HANDLE_METHOD
            && !di.decorator_artifacts.http_handlers.contains(class)
        {
            return Err(Diagnostic::new(format!(
                "{class}.{method}: 手書きの handle は Http.serve の入口に限ります"
            ))
            .located(
                &di.classes[class],
                layers.first().and_then(|layer| layer.span),
            ));
        }
        let mut mappings = HashSet::new();
        for layer in layers {
            let diagnostic =
                |message: String| Diagnostic::new(message).located(&di.classes[class], layer.span);
            for (hook, ty) in &layer.typed_errors {
                if ty != "Error"
                    && !di
                        .structs
                        .get(ty)
                        .is_some_and(|s| !s.is_enum() && s.type_params.is_empty())
                {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): error の引数 {ty} は具体的な struct または Error です"
                    )));
                }
                if !mappings.insert((layer.method_level, ty)) {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): 同じ階層の error({ty}) が重複しています"
                    )));
                }
                // Only the return type depends on the specialization.
                if template {
                    continue;
                }
                let http =
                    class != &di.entry_class || !di.decorator_artifacts.http_handlers.is_empty();
                let expected = if !entry {
                    crate::method_return_type(di, class, method)?
                } else if http {
                    ValType::Struct(crate::HTTP_RESPONSE_STRUCT.into())
                } else {
                    ValType::Double
                };
                let actual = crate::method_return_type(di, &layer.provider, hook)?;
                if actual != expected {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): {}.error({ty}) の戻り型は {} が必要です（指定 {}）",
                        layer.provider,
                        crate::sem::types::format_val_type(&expected),
                        crate::sem::types::format_val_type(&actual)
                    )));
                }
            }
            for call in layer.before.iter().chain(&layer.after).chain(&layer.error) {
                let Expr::MethodCall { method: hook, .. } = call else {
                    unreachable!()
                };
                let ty = crate::method_return_type(di, &layer.provider, hook)?;
                if !matches!(ty, ValType::Void | ValType::Double) {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): {}.{hook} は void / double を返してください",
                        layer.provider
                    )));
                }
            }
        }
    }
    Ok(())
}
