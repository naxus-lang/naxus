//! Resolve provider-owned sources without making a provider reference a
//! first-class value. Only a direct typed instance method crosses the C ABI.
use super::*;

type Views = HashMap<(String, String), (usize, String, usize)>;

pub(super) fn prepare(di: &mut ResolvedDi) -> Result<()> {
    let mut views = Views::new();
    let mut sources = HashMap::new();
    for c in di.classes.values() {
        for (index, field) in c.instance_fields.iter().enumerate() {
            if !field.type_name.starts_with("Subject<") {
                continue;
            }
            let (ty, cap) = field
                .type_name
                .split_once('@')
                .unwrap_or((&field.type_name, "0"));
            let item = ty
                .strip_prefix("Subject<")
                .and_then(|t| t.strip_suffix('>'))
                .unwrap_or("");
            let cap = cap
                .parse::<usize>()
                .map_err(|_| err("arena 容量が不正です"))?;
            if cap > 0 {
                di.decorator_artifacts.regions = true;
            }
            if !matches!(item, "int" | "double" | "string" | "boolean")
                || !di.providers.contains(&c.name)
            {
                return Err(err(
                    "Provider のスカラー Subject<T> はアプリ共有の発行元に限定されます",
                )
                .located(c, None));
            }
            sources.insert(
                (c.name.clone(), field.name.clone()),
                (index, item.to_owned(), cap),
            );
        }
    }
    if sources.is_empty() {
        return Ok(());
    }
    for c in di.classes.values() {
        for m in &c.methods {
            if !m
                .return_type_name
                .as_deref()
                .is_some_and(|t| t.starts_with("Observable<"))
            {
                continue;
            }
            let invalid = || {
                err("Observable<T> は共有 Provider の同型の Subject<T> を直接返してください")
                    .located(c, m.span)
            };
            if m.is_async
                || !m.params.is_empty()
                || !m.type_params.is_empty()
                || !m.decorators.is_empty()
            {
                return Err(invalid());
            }
            let [Stmt::Return(value)] = m.body.stmts.as_slice() else {
                return Err(invalid());
            };
            let target = match value {
                Expr::MethodCall {
                    receiver,
                    method,
                    args,
                    type_args,
                    ..
                } if method == "asObservable" && args.is_empty() && type_args.is_empty() => {
                    receiver.as_ref()
                }
                _ => value,
            };
            let Expr::Field { object, field } = target else {
                return Err(invalid());
            };
            if !matches!(**object, Expr::This) {
                return Err(invalid());
            }
            let index = sources
                .get(&(c.name.clone(), field.clone()))
                .ok_or_else(invalid)?;
            if m.return_type_name.as_ref() != Some(&format!("Observable<{}>", index.1)) {
                return Err(invalid());
            }
            views.insert((c.name.clone(), m.name.clone()), index.clone());
        }
    }
    di.decorator_artifacts.allocation_errors = true;
    di.decorator_artifacts.provider_subscriptions = true;
    for c in di.classes.values_mut() {
        let mut owner = false;
        let mut methods = Vec::new();
        for mut m in c.methods.clone() {
            if views.contains_key(&(c.name.clone(), m.name.clone())) {
                continue;
            }
            rewrite(c, &mut m.body, &sources, &views, &mut owner, m.is_async)
                .map_err(|e| e.located(c, m.span))?;
            methods.push(m);
        }
        c.methods = methods;
        for field in &mut c.instance_fields {
            if field.type_name.starts_with("Subject<") {
                field.name = format!("#source.{}", field.name);
                field.type_name = "native".into();
            }
        }
        if owner {
            c.instance_fields.push(ClassField {
                name: "#tickets".into(),
                type_name: "native".into(),
            });
        }
    }
    Ok(())
}

fn rewrite(
    c: &ClassDecl,
    b: &mut Block,
    sources: &Views,
    views: &Views,
    owner: &mut bool,
    asynchronous: bool,
) -> Result<()> {
    for stmt in &mut b.stmts {
        if let Stmt::Expr(Expr::Call { callee, args }) = stmt
            && callee == "#await"
            && let [
                Expr::MethodCall {
                    receiver,
                    method,
                    args,
                    type_args,
                    ..
                },
            ] = args.as_mut_slice()
            && method == "nextAsync"
            && let Expr::Field { object, field } = &**receiver
            && matches!(**object, Expr::This)
            && let Some((index, item, _)) = sources.get(&(c.name.clone(), field.clone()))
        {
            if !asynchronous || !type_args.is_empty() || args.len() != 1 {
                return Err(err("await nextAsync(value) には async メソッドが必要です"));
            }
            *stmt = Stmt::Expr(Expr::Call {
                callee: format!("#rx:emit:{index}:{item}"),
                args: std::mem::take(args),
            });
            continue;
        }
        match stmt {
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                rewrite(c, then_branch, sources, views, owner, asynchronous)?;
                if let Some(b) = else_branch {
                    rewrite(c, b, sources, views, owner, asynchronous)?
                }
            }
            Stmt::For { body, .. } | Stmt::Block(body) | Stmt::WithScope { body, .. } => {
                rewrite(c, body, sources, views, owner, asynchronous)?
            }
            Stmt::Match { arms, .. } => {
                for arm in arms {
                    rewrite(c, &mut arm.body, sources, views, owner, asynchronous)?
                }
            }
            Stmt::Expr(Expr::MethodCall {
                receiver,
                method,
                args,
                type_args,
                ..
            }) if type_args.is_empty() => {
                if method == "next"
                    && let Expr::Field { object, field } = &**receiver
                    && matches!(**object, Expr::This)
                    && let Some((index, item, _)) = sources.get(&(c.name.clone(), field.clone()))
                {
                    if args.len() != 1 {
                        return Err(err("next(value) には値が一つ必要です"));
                    }
                    *stmt = Stmt::Expr(Expr::Call {
                        callee: format!("#rx:emit:{index}:{item}"),
                        args: std::mem::take(args),
                    });
                    continue;
                }
                if !matches!(method.as_str(), "subscribe" | "subscribeAsync") {
                    continue;
                }
                let Expr::MethodCall {
                    receiver: base,
                    method: get,
                    args: get_args,
                    type_args: get_types,
                    ..
                } = &**receiver
                else {
                    continue;
                };
                let Expr::Field { object, field } = &**base else {
                    continue;
                };
                if !matches!(**object, Expr::This) || !get_args.is_empty() || !get_types.is_empty()
                {
                    continue;
                }
                let Some(dep) = c.ctor_params.iter().find(|p| p.name == *field) else {
                    continue;
                };
                let Some((index, item, cap)) = views.get(&(dep.type_name.clone(), get.clone()))
                else {
                    continue;
                };
                let invalid = || {
                    err(
                        "Provider 購読は subscribe(this, x => this.handler(x)) を使用し、handler は (T): void または async (T): Future<void> としてください",
                    )
                };
                let [
                    Expr::This,
                    Expr::Arrow {
                        params,
                        body,
                        is_async: false,
                    },
                ] = args.as_slice()
                else {
                    return Err(invalid());
                };
                let [param] = params.as_slice() else {
                    return Err(invalid());
                };
                let [Stmt::Return(call) | Stmt::Expr(call)] = body.stmts.as_slice() else {
                    return Err(invalid());
                };
                let Expr::MethodCall {
                    receiver: r,
                    method: target,
                    args: values,
                    type_args: types,
                    ..
                } = call
                else {
                    return Err(invalid());
                };
                if !matches!(**r, Expr::This)
                    || !types.is_empty()
                    || (!param.type_name.is_empty() && param.type_name != *item)
                    || !matches!(values.as_slice(),[Expr::Variable{name,..}] if *name==param.name)
                {
                    return Err(invalid());
                }
                let Some(handler) = c.methods.iter().find(|m| m.name == *target) else {
                    return Err(invalid());
                };
                if handler.is_async != (method == "subscribeAsync")
                    || !handler.type_params.is_empty()
                    || !handler.decorators.is_empty()
                    || (if handler.is_async {
                        !matches!(
                            handler.return_type_name.as_deref(),
                            Some("Future<void>") | None
                        ) || !super::super::object::block_returns(&handler.body).is_empty()
                    } else {
                        handler.return_type_name.as_deref() != Some("void")
                    })
                    || !matches!(handler.params.as_slice(),[p] if p.type_name==*item&&!p.is_variadic)
                {
                    return Err(invalid());
                }
                *owner = true;
                *stmt = Stmt::Expr(Expr::Call {
                    callee: format!("#rx:bind:{index}:{field}:{target}:{item}:{cap}"),
                    args: vec![],
                });
            }
            _ => {}
        }
    }
    Ok(())
}
