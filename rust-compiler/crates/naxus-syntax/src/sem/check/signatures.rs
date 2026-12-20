//! Prepare concrete signatures before checking callers in declaration order.
use super::*;

pub(super) fn prepare(di: &mut ResolvedDi) -> Result<(), Diagnostic> {
    for class in di.classes.values_mut() {
        if class.kind == DeclKind::Namespace
            || !class.type_params.is_empty()
            || crate::sem::decorators::is_decorator_definition_class(class)
        {
            continue;
        }
        for i in 0..class.methods.len() {
            if class.methods[i].type_params.is_empty() {
                specialize::prepare(&mut class.methods[i], &mut di.structs)
                    .map_err(|d| d.located(class, class.methods[i].span))?;
            }
        }
    }
    // Materialize signature types before checking callers, independently of
    // class order or the presence of a matching construction in a body.
    let mut concrete = HashMap::new();
    for class in di.classes.values().filter(|c| c.type_params.is_empty()) {
        for method in &class.methods {
            if !method.type_params.is_empty()
                || crate::sem::applied::is_expression_factory(di, &class.name, method)
            {
                continue;
            }
            for ty in method
                .params
                .iter()
                .map(|p| &p.type_name)
                .chain(&method.return_type_name)
            {
                let Some((name, args)) = crate::sem::types::split_angle_type(ty) else {
                    continue;
                };
                if let Some(decl) = di.structs.get(&name) {
                    crate::sem::generics::ensure_monomorph_in_map(
                        &mut concrete,
                        &di.structs,
                        decl,
                        &args,
                    )
                    .map_err(|d| d.located(class, method.span))?;
                }
            }
        }
    }
    di.structs.extend(concrete);
    Ok(())
}
