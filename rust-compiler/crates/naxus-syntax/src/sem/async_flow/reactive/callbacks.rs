use super::*;

impl Lower<'_> {
    // A rendezvous has no pending queue. Each inner Future is consumed before
    // the producer can emit another item, so no borrowed input crosses a task.
    pub(super) fn future_callback(
        &mut self,
        e: &Expr,
        env: &Env,
        out: &mut Vec<Stmt>,
    ) -> Result<Closure> {
        let mut f = self.freeze(e, env, out, 1, 1)?;
        let Some(Stmt::Return(v)) = f.body.stmts.last_mut() else {
            return Err(err("Future を返す関数を指定してください"));
        };
        if !self.future(v, env) {
            return Err(err("Future を返す関数を指定してください"));
        }
        *v = Expr::Call {
            callee: "#await".into(),
            args: vec![v.clone()],
        };
        f.is_async = true;
        Ok(f)
    }

    pub(super) fn freeze(
        &mut self,
        e: &Expr,
        env: &Env,
        out: &mut Vec<Stmt>,
        min: usize,
        max: usize,
    ) -> Result<Closure> {
        let mut f = env.closure(e, "")?;
        if f.is_async || !(min..=max).contains(&f.params.len()) {
            return Err(err("同期コールバックの引数数または async 指定が不正です"));
        }
        let pattern = match f.body.stmts.first() {
            Some(Stmt::Let {
                type_ann: Some(t),
                init: Some(Expr::Variable { name, .. }),
                ..
            }) if name == "#argument" => t.type_args.as_slice(),
            _ => &[],
        };
        let mut names = std::collections::BTreeSet::new();
        let mut unknown = None;
        let local = |name: &str| {
            f.body
                .stmts
                .iter()
                .any(|s| matches!(s, Stmt::Let { name: n, .. } if n == name))
        };
        let mut invalid = false;
        crate::visit::walk_stmts(&f.body.stmts, &mut |v| match v {
            Expr::Arrow { .. } => invalid = true,
            Expr::Call { callee, .. } if env.functions.contains_key(callee) => invalid = true,
            Expr::IndexAssign { object, .. }
                if variable(object).is_some_and(|n| env.hints.contains_key(n)) =>
            {
                invalid = true
            }
            Expr::Assign { name, .. } if !local(name) => invalid = true,
            Expr::Variable { name, .. }
                if !pattern.contains(name) && !f.params.iter().any(|p| p.name == *name) =>
            {
                if env.hints.contains_key(name) {
                    names.insert(name.clone());
                } else if !local(name)
                    && !matches!(name.as_str(), "this" | "console" | "Task" | "Overflow")
                {
                    unknown = Some(name.clone());
                }
                if env.reactive.as_ref().is_some_and(|r| r.contains(name))
                    || env.functions.contains_key(name)
                {
                    invalid = true
                }
            }
            _ => {}
        });
        if invalid {
            return Err(err(
                "購読の捕捉は読み取り専用です。再入、外部関数の保持はできません",
            ));
        }
        if let Some(name) = unknown {
            return Err(err(&format!(
                "購読で捕捉する {name} は型が確定した読み取り専用の値に限ります"
            )));
        }
        for name in names {
            let t = &env.hints[&name];
            scalar_default(t)?;
            let local = self.flag(out, var(f.captures.get(&name).unwrap_or(&name)));
            f.captures.insert(name, local);
        }
        Ok(f)
    }

    // A borrowed callback can only project scalar fields or read list items.
    // Count all uses, including nested arguments, to reject passing the owner
    // to a helper that could mutate it or retain an alias.
    pub(super) fn check_projection(&self, f: &Closure, item: &str) -> Result<()> {
        let param = &f.params[0];
        if !param.type_name.is_empty() && param.type_name != item {
            return Err(err("通知引数の型が一致しません"));
        }
        let is_param = |v: &Expr| variable(v) == Some(param.name.as_str());
        let mut uses = 0;
        let mut reads = 0;
        let mut invalid = false;
        crate::visit::walk_stmts(&f.body.stmts, &mut |e| match e {
            Expr::Variable { .. } if is_param(e) => uses += 1,
            Expr::Assign { name, .. } if *name == param.name => invalid = true,
            Expr::Field { object, field }
                if is_param(object)
                    && self.di.structs.get(item).is_some_and(|s| {
                        s.fields
                            .iter()
                            .any(|p| p.name == *field && scalar_default(&p.type_name).is_ok())
                    }) =>
            {
                reads += 1
            }
            Expr::Index { object, .. } if item.starts_with("List<") && is_param(object) => {
                reads += 1
            }
            Expr::MethodCall {
                receiver,
                method,
                args,
                ..
            } if item.starts_with("List<")
                && is_param(receiver)
                && method == "length"
                && args.is_empty() =>
            {
                reads += 1
            }
            _ => {}
        });
        if invalid || uses != reads {
            return Err(err("通知中の借用値は読み取り専用です"));
        }
        Ok(())
    }
    pub(super) fn observer(
        &mut self,
        f: &Closure,
        value: Option<Expr>,
        active: &str,
        borrowed: bool,
        out: &mut Vec<Stmt>,
    ) -> Result<()> {
        let mut sub = Env::default();
        sub.renames = f.captures.clone();
        if let Some(v) = value {
            let p = &f.params[0];
            if let Expr::AnonStructLit { fields } = &v {
                if fields.is_empty() || fields.iter().any(|(_, e)| variable(e).is_none()) {
                    return Err(err("通知のフィールドを確認してください"));
                }
                sub.fields.insert(
                    p.name.clone(),
                    fields
                        .iter()
                        .map(|(k, v)| (k.clone(), variable(v).unwrap().to_string()))
                        .collect(),
                );
            } else {
                let key = if borrowed {
                    variable(&v)
                        .ok_or_else(|| err("借用元がありません"))?
                        .to_owned()
                } else {
                    let key = self.fresh();
                    out.push(bind(key.clone(), v, ty(&p.type_name)));
                    key
                };
                sub.renames.insert(p.name.clone(), key);
            }
            if let Some(handle) = f.params.get(1) {
                if !matches!(handle.type_name.as_str(), "" | "Subscription")
                    || handle.name == p.name
                {
                    return Err(err("第2引数は解除用の Subscription です"));
                }
                sub.reactive
                    .get_or_insert_with(Default::default)
                    .handles
                    .insert(handle.name.clone(), active.into());
            }
        }
        let mut b = f.body.clone();
        if let Some(Stmt::Return(v)) = b.stmts.last_mut() {
            *b.stmts.last_mut().unwrap() = Stmt::Expr(v.clone());
        }
        if let Some(Stmt::Let {
            name,
            type_ann,
            init: Some(Expr::Variable { name: arg, .. }),
        }) = b.stmts.first()
            && name == "#array"
            && arg == "#argument"
            && let Some(fields) = sub.fields.get(arg)
        {
            let ann = type_ann.clone();
            let mut values = fields
                .iter()
                .map(|(k, n)| (k.clone(), var(n)))
                .collect::<Vec<_>>();
            values.sort_by_key(|(k, _)| k.parse::<usize>().unwrap_or(usize::MAX));
            let old = std::mem::replace(&mut self.inline, true);
            self.unpack("#array".into(), ann, values, &mut sub, out)?;
            self.inline = old;
            b.stmts.remove(0);
            b.spans.remove(0);
        }
        let prev = std::mem::replace(&mut self.asynchronous, f.is_async);
        let result = self.inline_block(&mut b, &mut sub, out);
        self.asynchronous = prev;

        result
    }
}
