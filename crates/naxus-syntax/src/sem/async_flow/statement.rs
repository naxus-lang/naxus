use super::*;

impl Lower<'_> {
    pub(super) fn stmt(&mut self, stmt: Stmt, env: &mut Env, out: &mut Vec<Stmt>) -> Result<()> {
        // A parent continuation stays in its lexical block. Drain it before
        // control can leave that block or another group can start.
        if env.parent.is_some() {
            let mut flush = !matches!(
                stmt,
                Stmt::Let { .. } | Stmt::Expr(_) | Stmt::SetField { .. } | Stmt::Return(_)
            );
            crate::visit::walk_stmts(std::slice::from_ref(&stmt), &mut |e| {
                flush |= matches!(task(e), Some(("spawn" | "all", _)))
            });
            if flush {
                Self::finish_parent(env, out);
            }
        }
        if self.reactive_stmt(&stmt, env, out)? {
            return Ok(());
        }
        if let Stmt::Expr(Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        }) = &stmt
            && method == "add"
            && let Expr::Variable { name, .. } = &**receiver
            && let Some(list) = env.lists.get(name)
        {
            let [handler] = args.as_slice() else {
                return Err(err("関数を一つ指定してください"));
            };
            return self.register(list, env.closure(handler, &list.signature)?, env, out);
        }
        if let Stmt::For {
            init: Some(init),
            body,
            ..
        } = &stmt
            && let Stmt::Let {
                name,
                init: Some(Expr::Call { callee, args }),
                ..
            } = &**init
            && matches!(callee.as_str(), "#stream" | "#each")
        {
            let stream = callee == "#stream";
            if stream && self.consume_events(name, &args[0], body, env, out)? {
                return Ok(());
            }
            let mut early = false;
            crate::visit::walk_stmts(&body.stmts, &mut |e| {
                early |= matches!(e,Expr::Call{callee,..} if callee=="#stream.break")
            });
            if stream && early {
                let active = self.fresh();
                let mut expanded = vec![];
                self.enumerate(name, &args[0], body, env, &mut expanded, true)?;
                let close = if matches!(expanded.last(),Some(Stmt::Expr(Expr::Call{callee,..})) if callee=="#event:19")
                {
                    expanded.pop()
                } else {
                    None
                };
                let mut lowered = block(expanded);
                guard_returns(&mut lowered, "", &active)?;
                out.push(bind(active, Expr::Bool(true), None));
                out.extend(lowered.stmts);
                out.extend(close);
                return Ok(());
            }
            return self.enumerate(name, &args[0], body, env, out, stream);
        }
        if let Stmt::Expr(Expr::Call { callee, args }) = &stmt
            && callee == "#produce"
        {
            let (name, t, mut body, subscriptions) = env
                .consumer
                .clone()
                .ok_or_else(|| err("yield は async * 内だけで使用できます"))?;
            let mut sub = env.clone();
            sub.consumer = None;
            sub.reactive = subscriptions;
            let v = self.expr(args[0].clone(), env, out, false)?;
            let id = self.fresh();
            sub.hints.insert(name.clone(), t.clone());
            sub.renames.insert(name, id.clone());
            self.block(&mut body, &mut sub)?;
            let parent = env.consumer.as_ref().and_then(|c| c.3.as_deref());
            if reactive::moved_outer(parent, &sub) {
                return Err(err("外側の Subscription を子ブロックで移動できません"));
            }
            body.stmts.insert(0, bind(id, v, ty(&t)));
            body.spans.insert(0, Default::default());
            out.push(Stmt::Block(body));
            return Ok(());
        }
        let s = match stmt {
            Stmt::Let {
                name,
                type_ann,
                init: Some(v),
            } => {
                if let Expr::New {
                    type_name,
                    type_args,
                    ..
                } = &v
                    && type_name == "List"
                    && let [sig] = type_args.as_slice()
                    && sig.starts_with("#fn:")
                {
                    let list = self.new_handlers(sig, out);
                    env.lists.insert(name, list);
                    return Ok(());
                }
                if let Some(m) = self.method(&v)
                    && let Some(result) = &m.return_type_name
                    && result.starts_with("List<#fn:")
                {
                    let Expr::MethodCall { args, receiver, .. } = v else {
                        unreachable!()
                    };
                    if !matches!(*receiver, Expr::This) {
                        return Err(err("関数リストは同じクラス内で生成してください"));
                    }
                    let mut scope = self.arguments(&m.params, args, env, out)?;
                    let mut b = m.body;
                    let Some(Stmt::Return(Expr::Variable { name: key, .. })) = b.stmts.pop() else {
                        return Err(err("関数リストを末尾で返してください"));
                    };
                    self.inline_block(&mut b, &mut scope, out)?;
                    let list = scope
                        .lists
                        .remove(&key)
                        .ok_or_else(|| err("関数リストが必要です"))?;
                    if result != &format!("List<{}>", list.signature) {
                        return Err(err("関数リストの戻り型が一致しません"));
                    }
                    env.lists.insert(name, list);
                    return Ok(());
                }
                if let Expr::ArrayLit { elements } = &v
                    && !elements.is_empty() && elements.iter().all(|v| {
                    matches!(v, Expr::Arrow { .. })
                        || matches!(v,Expr::Variable{name,..} if env.functions.contains_key(name))
                }) {
                    env.handlers.insert(
                        name,
                        elements
                            .iter()
                            .map(|e| env.closure(e, ""))
                            .collect::<Result<Vec<_>>>()?,
                    );
                    return Ok(());
                }
                if matches!(&v,Expr::Call{callee,..} if callee=="#controller") {
                    let id = self.save(out, event(7, vec![]), None);
                    env.controllers.insert(name.clone());
                    env.signals.insert(name, id);
                    return Ok(());
                }
                if let Expr::Field { field, .. } = &v
                    && field == "signal"
                    && let Some(id) = signal_id(&v, env)
                {
                    env.signals.insert(name, id);
                    return Ok(());
                }
                if matches!(task(&v), Some(("readLinesAsync", _))) || self.generator(&v).is_some() {
                    env.streams.insert(name, v);
                    return Ok(());
                }
                let ann = type_ann.as_ref().map_or("", |t| t.name.as_str());
                if env.consumed.contains(&name)
                    || env.functions.contains_key(&name)
                    || env.pending.iter().any(|(n, _, _)| *n == name)
                    || env.fields.contains_key(&name)
                {
                    return Err(err("変数が重複しています"));
                }
                if let Expr::Variable { name: from, .. } = &v
                    && let Some(p) = env.pending.iter_mut().find(|p| p.0 == *from)
                {
                    env.consumed.insert(from.clone());
                    p.0 = name;
                    return Ok(());
                }
                if let Expr::Ternary {
                    cond,
                    then_expr,
                    else_expr,
                } = &v
                    && (ann.starts_with("#fn:")
                        || matches!(**then_expr, Expr::Arrow { .. })
                        || matches!(&**then_expr,Expr::Variable{name,..} if env.functions.contains_key(name)))
                {
                    let yes = env.closure(then_expr, ann)?;
                    let no = env.closure(else_expr, ann)?;
                    if yes.is_async
                        || no.is_async
                        || yes.params.len() != no.params.len()
                        || yes.result != no.result
                        || yes
                            .params
                            .iter()
                            .zip(&no.params)
                            .any(|(a, b)| a.type_name != b.type_name)
                    {
                        return Err(err("条件式には同じ同期関数型を指定してください"));
                    }
                    let test = self.expr(*cond.clone(), env, out, false)?;
                    let test = self.save(out, test, None);
                    let mut choice = yes.clone();
                    choice.params.iter_mut().for_each(|p| p.name = self.fresh());
                    let mut branch = |f: Closure| {
                        let callee = self.fresh();
                        env.functions.insert(callee.clone(), f);
                        block(vec![Stmt::Return(Expr::Call {
                            callee,
                            args: choice.params.iter().map(|p| var(&p.name)).collect(),
                        })])
                    };
                    choice.body = block(vec![Stmt::If {
                        cond: test,
                        then_branch: branch(yes),
                        else_branch: Some(branch(no)),
                    }]);
                    env.functions.insert(name, choice);
                    return Ok(());
                }
                if matches!(&v, Expr::Arrow { .. })
                    || matches!(&v,Expr::Variable{name,..} if env.functions.contains_key(name))
                {
                    let f = env.closure(&v, ann)?;
                    env.functions.insert(name, f);
                    return Ok(());
                }
                if let Some(m) = self.method(&v)
                    && matches!(m.body.stmts.last(), Some(Stmt::Return(Expr::Arrow { .. })))
                {
                    let Expr::MethodCall { args, .. } = v else {
                        unreachable!()
                    };
                    let mut scope = self.arguments(&m.params, args, env, out)?;
                    let mut body = m.body;
                    let Some(Stmt::Return(ret)) = body.stmts.pop() else {
                        unreachable!()
                    };
                    self.inline_block(&mut body, &mut scope, out)?;
                    let declared = m.return_type_name.as_deref().unwrap_or(ann);
                    let f = scope.closure(&ret, declared)?;
                    env.functions.insert(name, f);
                    return Ok(());
                }
                if matches!(task(&v), Some(("spawn", _))) || self.future(&v, env) {
                    let (job, spawn) = match task(&v) {
                        Some(("spawn", [e])) if self.asynchronous => (e.clone(), true),
                        Some(("spawn", _)) => {
                            return Err(err("Task.spawn は async 内で Future を 1 個受け取ります"));
                        }
                        _ => (v, false),
                    };
                    if matches!(task(&job), Some(("all", _))) {
                        return Err(err("Task.all は直接 await してください"));
                    }
                    if spawn
                        && let Expr::Variable { name: from, .. } = &job
                        && let Some(i) = env.pending.iter().position(|p| p.0 == *from && !p.2)
                    {
                        let (_, job, _) = env.pending.remove(i);
                        env.consumed.insert(from.clone());
                        env.pending.push((name, job, true));
                        return Ok(());
                    }
                    if type_ann.as_ref().is_some_and(|t| t.type_args.len() != 1) {
                        return Err(err("Future / Task の型引数は 1 つです"));
                    }
                    if !ann.is_empty() && ann != if spawn { "Task" } else { "Future" } {
                        return Err(err("Future / Task の型注釈を確認してください"));
                    }
                    if let Some(t) = &type_ann
                        && let Some(m) = self.method(&job)
                        && let Some(ret) = m.return_type_name
                        && ret != format!("Future<{}>", t.type_args.join(", "))
                    {
                        return Err(err("非同期の結果型が一致しません"));
                    }
                    if !self.future(&job, env) {
                        return Err(err("Task.spawn には Future が必要です"));
                    }
                    let job = self.prepare(job, env, out)?;
                    if spawn && env.cancellable.contains(&name) {
                        let id = self.save(out, event(7, vec![]), None);
                        env.signals.insert(name.clone(), id);
                    }
                    env.pending.push((name, job, spawn));
                    return Ok(());
                }
                if let Some(a) = await_arg(&v)
                    && let Some(("allSettled", [group])) = task(a)
                {
                    self.require_async()?;
                    self.combine = Some(Combine::Settled);
                    let parts = self.all(group.clone(), env, out)?;
                    let keys = type_ann
                        .filter(|t| t.name == "#pattern")
                        .ok_or_else(|| err("allSettled は分割代入してください"))?
                        .type_args;
                    if keys.len() != parts.len() {
                        return Err(err("allSettled の要素数が一致しません"));
                    }
                    for (i, key) in keys.into_iter().enumerate() {
                        let field = if name == "#array" {
                            i.to_string()
                        } else {
                            key.clone()
                        };
                        let (_, value) = parts
                            .iter()
                            .find(|(k, _)| k == &field)
                            .ok_or_else(|| err("allSettled の結果名が不正です"))?;
                        let Expr::Variable { name: id, .. } = value else {
                            return Err(err("結果が必要です"));
                        };
                        let code = env
                            .errors
                            .remove(id)
                            .ok_or_else(|| err("結果がありません"))?;
                        env.settled.insert(key, (value.clone(), code, None));
                    }
                    return Ok(());
                }
                if let Some(a) = await_arg(&v)
                    && let Some(("all", [group])) = task(a)
                {
                    self.require_async()?;
                    if let Some(values) = self.mapped(group, env, out)? {
                        if ann == "#pattern" {
                            return Err(err("可変長の結果は List で受け取ってください"));
                        }
                        let t = if self.inline {
                            let id = self.fresh();
                            env.renames.insert(name, id.clone());
                            id
                        } else {
                            name
                        };
                        out.push(bind(t, values, type_ann));
                        return Ok(());
                    }
                    let parts = self.all(group.clone(), env, out)?;
                    return self.unpack(name, type_ann, parts, env, out);
                }
                if ann == "#pattern" || matches!(v, Expr::AnonStructLit { .. }) && ann.is_empty() {
                    let parts = match v {
                        Expr::ArrayLit { elements } => elements
                            .into_iter()
                            .enumerate()
                            .map(|(i, e)| (i.to_string(), e))
                            .collect(),
                        Expr::AnonStructLit { fields } => fields,
                        Expr::Variable { name: source, .. } if env.fields.contains_key(&source) => {
                            let keys = &type_ann
                                .as_ref()
                                .ok_or_else(|| err("分割代入が必要です"))?
                                .type_args;
                            keys.iter()
                                .map(|k| {
                                    (
                                        k.clone(),
                                        Expr::Field {
                                            object: Box::new(var(&source)),
                                            field: k.clone(),
                                        },
                                    )
                                })
                                .collect()
                        }
                        other => {
                            let tmp = self.expr(other, env, out, false)?;
                            let obj = if matches!(tmp, Expr::Variable { .. }) {
                                tmp
                            } else {
                                self.save(out, tmp, None)
                            };
                            type_ann
                                .as_ref()
                                .unwrap()
                                .type_args
                                .iter()
                                .enumerate()
                                .map(|(i, n)| {
                                    if name == "#array" {
                                        (
                                            i.to_string(),
                                            Expr::Index {
                                                object: Box::new(obj.clone()),
                                                index: Box::new(Expr::Int(i as i64)),
                                            },
                                        )
                                    } else {
                                        (
                                            n.clone(),
                                            Expr::Field {
                                                object: Box::new(obj.clone()),
                                                field: n.clone(),
                                            },
                                        )
                                    }
                                })
                                .collect()
                        }
                    };
                    let mut evaluated = vec![];
                    for (key, e) in parts {
                        let x = self.expr(e, env, out, false)?;
                        evaluated.push((key, self.save(out, x, None)));
                    }
                    return self.unpack(name, type_ann, evaluated, env, out);
                }
                if let Some(hint) = type_ann
                    .as_ref()
                    .map(|t| t.name.clone())
                    .or_else(|| self.capture_type(env, &v))
                {
                    env.hints.insert(name.clone(), hint);
                }
                let val = self.expr(v, env, out, false)?;
                let target = if self.inline {
                    let t = self.fresh();
                    env.renames.insert(name, t.clone());
                    t
                } else {
                    name
                };
                bind(target, val, type_ann)
            }
            Stmt::Return(e) => {
                let value = self.expr(e, env, out, false)?;
                if env.parent.is_some() || env.pending.iter().any(|p| p.2) {
                    let result = self.save(out, value, None);
                    self.join(env, out)?;
                    Self::finish_parent(env, out);
                    Stmt::Return(result)
                } else {
                    Stmt::Return(value)
                }
            }
            Stmt::Throw(e) => Stmt::Throw(self.expr(e, env, out, false)?),
            Stmt::Expr(e) => {
                if let Some(a) = await_arg(&e)
                    && let Some(("all", [g])) = task(a)
                {
                    self.require_async()?;
                    if self.mapped(g, env, out)?.is_none() {
                        self.all(g.clone(), env, out)?;
                    }
                    return Ok(());
                }
                Stmt::Expr(self.expr(e, env, out, false)?)
            }
            Stmt::SetField { field, value } => Stmt::SetField {
                field,
                value: self.expr(value, env, out, false)?,
            },
            Stmt::Block(mut b) => {
                self.child(&mut b, env)?;
                Stmt::Block(b)
            }
            Stmt::If {
                cond,
                mut then_branch,
                mut else_branch,
            } => {
                let narrow = if let Expr::Field { object, field } = &cond
                    && field == "ok"
                    && let Expr::Variable { name, .. } = &**object
                    && env.settled.contains_key(name)
                {
                    Some(name.clone())
                } else {
                    None
                };
                let cond = self.expr(cond, env, out, false)?;
                let old = narrow
                    .as_ref()
                    .and_then(|n| env.settled.get_mut(n).unwrap().2.replace(true));
                self.child(&mut then_branch, env)?;
                if let Some(b) = &mut else_branch {
                    if let Some(n) = &narrow {
                        env.settled.get_mut(n).unwrap().2 = Some(false);
                    }
                    self.child(b, env)?;
                }
                if let Some(n) = narrow {
                    env.settled.get_mut(&n).unwrap().2 = old;
                }
                Stmt::If {
                    cond,
                    then_branch,
                    else_branch,
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                mut body,
            } => {
                let mut loop_env = env.clone();
                if let Some(init) = init.as_deref()
                    && let Stmt::Let {
                        name,
                        init: Some(v),
                        ..
                    } = init
                    && let Some(h) = self.capture_type(env, v)
                {
                    loop_env.hints.insert(name.clone(), h);
                }
                let env = if self.inline || !env.lists.is_empty() || env.reactive.is_some() {
                    &mut loop_env
                } else {
                    env
                };
                let init = if self.inline
                    && let Some(initial) = init
                {
                    let mut before = vec![];
                    self.stmt(*initial, env, &mut before)?;
                    if before.len() != 1 {
                        return Err(err("複雑なループ初期化は直前の let に分けてください"));
                    }
                    Some(Box::new(before.pop().unwrap()))
                } else {
                    init
                };
                self.child(&mut body, env)?;
                let mut local = vec![];
                let cond = cond
                    .map(|e| self.expr(e, env, &mut local, false))
                    .transpose()?;
                let step = step
                    .map(|e| self.expr(e, env, &mut local, false))
                    .transpose()?;
                if !local.is_empty() {
                    return Err(err("ループ条件の複雑な関数呼び出しは本体に移してください"));
                }
                Stmt::For {
                    init,
                    cond,
                    step,
                    body,
                }
            }
            Stmt::Match { subject, mut arms } => {
                for arm in &mut arms {
                    self.child(&mut arm.body, env)?
                }
                Stmt::Match {
                    subject: self.expr(subject, env, out, false)?,
                    arms,
                }
            }
            Stmt::WithScope {
                field,
                scope,
                binding,
                mut body,
            } => {
                let prev = std::mem::replace(&mut self.asynchronous, false);
                self.child(&mut body, env)?;
                self.asynchronous = prev;
                Stmt::WithScope {
                    field,
                    scope,
                    binding,
                    body,
                }
            }
            other => other,
        };
        out.push(s);
        Ok(())
    }
}
