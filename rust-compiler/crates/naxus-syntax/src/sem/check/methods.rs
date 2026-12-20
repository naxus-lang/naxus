//! Check ordinary bodies and reachable instantiations before rewriting calls.
use super::*;

pub(super) fn check(di: &mut ResolvedDi, calls: &mut ResolvedCalls) -> Result<(), Diagnostic> {
    let mut class_names: Vec<String> = di
        .classes
        .keys()
        .filter(|name| {
            **name != MAP_BUILTIN && **name != LIST_BUILTIN && **name != PG_CONNECTION_BUILTIN
        })
        .cloned()
        .collect();
    class_names.sort();
    let mut pending = std::collections::VecDeque::new();
    let mut rewrites = Vec::new();
    for class_name in class_names {
        let class = di
            .classes
            .get(&class_name)
            .expect("class name from keys")
            .clone();
        if class.kind == DeclKind::Namespace {
            // Namespace constructors and their bodies were checked at resolution.
            continue;
        }
        if crate::sem::decorators::is_decorator_definition_class(&class) {
            continue;
        }
        if class.kind == DeclKind::Object && class.type_params.is_empty() {
            crate::sem::object::validate_object(di, &class)?;
        }
        for method in class.methods.iter() {
            let where_at = format!(
                "class {}.{}()",
                class.name,
                crate::sem::overload::source_name(&method.name)
            );
            // Generic objects are not runtime values. A factory's body is checked
            // at the call, where the type arguments are known.
            if class.kind == DeclKind::Object && !class.type_params.is_empty() {
                continue;
            }
            if crate::sem::applied::is_expression_factory(di, &class.name, method) {
                if let Some(hooks) = di
                    .decorator_artifacts
                    .method_hooks
                    .get(&(class.name.clone(), method.name.clone()))
                {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: 実行時に呼び出されない式ファクトリには Interceptor を適用できません"
                    )).located(&class, hooks.first().and_then(|hook| hook.span)));
                }
                continue;
            }
            if !method.type_params.is_empty() {
                specialize::validate(di, &class, method)
                    .map_err(|d| d.located(&class, method.span))?;
                continue;
            }
            let uses = check_method(di, &class, method, &where_at, calls)?;
            for (span, key) in uses.calls() {
                pending.push_back((
                    key.clone(),
                    Vec::<Instance>::new(),
                    Diagnostic::new("").located(&class, Some(span)),
                ));
            }
            rewrites.push((class_name.clone(), method.name.clone(), uses));
        }
    }
    // Keep the original templates visible throughout inference. Only replace
    // call targets after all concrete declarations have passed normal checking.
    let generated = check_instances(di, pending, calls)?;
    for (owner, name, uses) in rewrites {
        let method = di
            .classes
            .get_mut(&owner)
            .unwrap()
            .methods
            .iter_mut()
            .find(|m| m.name == name)
            .unwrap();
        uses.apply(method);
    }
    for (owner, method) in generated {
        di.classes.get_mut(&owner).unwrap().methods.push(method);
    }
    Ok(())
}

pub(super) fn check_method(
    di: &mut ResolvedDi,
    class: &ClassDecl,
    method: &MethodDecl,
    where_at: &str,
    calls: &mut ResolvedCalls,
) -> Result<Uses, Diagnostic> {
    let mut uses = Uses::default();
    let param_types = method_param_types(di, method).map_err(|d| d.located(class, method.span))?;
    let mut projection_structs = HashMap::new();
    let falls_through;
    {
        let mut extents = crate::sem::array::Extents::default();
        for (name, ty) in &param_types {
            extents.bind(name, ty, None);
        }
        let live = std::cell::OnceCell::new();
        let mut ctx = MethodCheck {
            body: &method.body,
            live: &live,
            uses: &mut uses,
            calls,
            extents,
            class,
            di,
            params: method_param_set(method),
            param_types,
            locals: HashSet::new(),
            local_types: HashMap::new(),
            ownership: Ownership::default(),
            in_callback: false,
            projection_structs: &mut projection_structs,
        };
        falls_through = check_block(&mut ctx, &method.body, where_at)?.is_some();
    }
    for name in ["DecimalError", "BoundsError"] {
        if projection_structs.contains_key(name) {
            di.decorator_artifacts.errors.insert(name.into());
        }
    }
    di.decorator_artifacts.allocation_errors |= uses.allocation_errors;
    di.structs.extend(projection_structs);
    let result =
        infer_method_return(di, class, method).map_err(|d| d.located(class, method.span))?;
    if falls_through && result != ValType::Void {
        return Err(err(where_at, "全ての経路で return または throw が必要です")
            .located(class, method.span));
    }
    let forward_local = match method.body.stmts.as_slice() {
        [
            ..,
            Stmt::Let {
                name,
                init:
                    Some(
                        Expr::New { .. }
                        | Expr::MethodCall { .. }
                        | Expr::StructLit { .. }
                        | Expr::ArrayLit { .. },
                    ),
                ..
            },
            Stmt::Return(Expr::Variable { name: returned, .. }),
        ] if name == returned => Some(name.clone()),
        _ => None,
    };
    di.ownership.methods.insert(
        (class.name.clone(), method.name.clone()),
        crate::ownership::MethodPlan {
            result,
            forward_local,
        },
    );
    Ok(uses)
}
