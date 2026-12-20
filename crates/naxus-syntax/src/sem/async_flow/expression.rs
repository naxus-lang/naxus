use super::*;

impl Lower<'_> {
    pub(super) fn expr(
        &mut self,
        e: Expr,
        env: &mut Env,
        out: &mut Vec<Stmt>,
        drive: bool,
    ) -> Result<Expr> {
        if let Expr::MethodCall { args, .. } = &e
            && let Some(m) = self.method(&e)
            && m.params.iter().any(|p| p.type_name == "AbortSignal")
        {
            for (p, arg) in m.params.iter().zip(args) {
                if p.type_name == "AbortSignal" && signal_id(arg, env).is_none() {
                    return Err(err("AbortSignal が必要です"));
                }
            }
        }
        if let Some(v) = self.event_expr(&e, env, out, drive)? {
            return Ok(v);
        }
        if let Some(arg) = await_arg(&e) {
            self.require_async()?;
            return self.expr(arg.clone(), env, out, true);
        }
        if let Some((op, args)) = task(&e) {
            return match (op, args) {
                ("run", [v]) if !self.asynchronous && !drive => {
                    self.expr(v.clone(), env, out, true)
                }
                ("yield", []) if drive => {
                    if let Some(id) = &self.signal {
                        out.push(Stmt::Expr(event(17, vec![id.clone()])));
                    }
                    if let Some(limit) = &self.limit {
                        out.push(Stmt::Expr(event(18, vec![limit.clone()])));
                    }

                    if env.pending.iter().any(|p| p.2) {
                        self.join(env, out)?;
                        if env.parent.is_some() {
                            return Ok(Expr::Call {
                                callee: resume::BOUNDARY.into(),
                                args: vec![],
                            });
                        }
                    }
                    Ok(Expr::Call {
                        callee: resume::YIELD.into(),
                        args: vec![],
                    })
                }
                _ => Err(err("Task の引数・起動位置、await の有無を確認してください")),
            };
        }
        if let Expr::Variable { name, .. } | Expr::Assign { name, .. } = &e {
            if env.pending.iter().any(|(_, job, _)| borrowed(job, name))
                || env
                    .parent
                    .as_ref()
                    .is_some_and(|p| p.waits.values().any(|i| borrowed(&p.loans[*i], name)))
            {
                return Err(err(format!("Future が {name} を借用中です")));
            }
        }
        if let Expr::Variable { name, .. } = &e {
            if let Some(i) = env.pending.iter().position(|p| p.0 == *name) {
                if !drive {
                    return Err(err("Future を await してください"));
                }
                if env.pending[i].2 {
                    self.join(env, out)?;
                    Self::wait(env, out, name);
                    return env
                        .ready
                        .remove(name)
                        .ok_or_else(|| err("Task の結果がありません"));
                }
                let (_, job, _) = env.pending.remove(i);
                env.consumed.insert(name.clone());
                return self.expr(job, env, out, true);
            }
            if env.consumed.contains(name) {
                if drive && let Some(target) = env.ready.remove(name) {
                    Self::wait(env, out, name);
                    return Ok(target);
                }
                return Err(err("Future / Task は移動済みまたは取得済みです"));
            }
        }
        if drive != self.future(&e, env) {
            return Err(err(if drive {
                "await には Future または Task が必要です"
            } else {
                "Future が未 await です"
            }));
        }
        let mut e = e;
        if let Expr::Call { callee, args } = &e
            && let Some(f) = env.functions.get(callee).cloned()
        {
            return self.invoke(f, args.clone(), env, out);
        }
        // A direct await in a child must yield to its siblings as well.
        if drive
            && self.group
            && let Some(m) = self.method(&e)
            && let Expr::MethodCall { receiver, args, .. } = &e
            && (matches!(**receiver, Expr::This) || stateless(&m))
            && m.decorators.is_empty()
            && self.class.decorators.is_empty()
            && (m.body.stmts.iter().all(safe_inline) || can_branch(&m))
        {
            let f = Closure {
                result: async_result(&m).to_owned(),
                params: m.params,
                body: m.body,
                captures: HashMap::new(),
                is_async: true,
            };
            return self.invoke(f, args.clone(), env, out);
        }
        if drive
            && self.group
            && let Some(m) = self.method(&e)
        {
            let mut suspends = false;
            crate::visit::walk_stmts(&m.body.stmts, &mut |e| suspends |= await_arg(e).is_some());
            if suspends {
                return Err(err(format!("{} の中断位置を展開できません", m.name)));
            }
        }
        if let Some(m) = self.method(&e)
            && template(&m)
            && let Expr::MethodCall { receiver, args, .. } = e
        {
            if !matches!(*receiver, Expr::This) {
                return Err(err("関数引数のメソッドは同じクラスで使用してください"));
            }
            let f = Closure {
                params: m.params,
                body: m.body,
                captures: HashMap::new(),
                is_async: m.is_async,
                result: m
                    .return_type_name
                    .map(|r| {
                        r.strip_prefix("Future<")
                            .and_then(|v| v.strip_suffix('>'))
                            .unwrap_or(&r)
                            .to_owned()
                    })
                    .unwrap_or_default(),
            };
            return self.invoke(f, args, env, out);
        }
        if let Expr::Field { object, field } = &e
            && let Expr::Variable { name, .. } = &**object
            && let Some(map) = env.fields.get(name)
        {
            return map
                .get(field)
                .map(|n| var(n))
                .ok_or_else(|| err(format!("フィールド {field} がありません")));
        }
        if let Expr::MethodCall { args, .. } = &e
            && let Some(m) = self.method(&e)
            && m.params.iter().any(|p| p.type_name == "AbortSignal")
        {
            let mut fixed = vec![];
            for (p, v) in m.params.iter().zip(args) {
                fixed.push(if p.type_name == "AbortSignal" {
                    signal_id(v, env).ok_or_else(|| err("AbortSignal が必要です"))?
                } else {
                    self.expr(v.clone(), env, out, false)?
                });
            }
            if args.len() != m.params.len() {
                return Err(err("引数の数が一致しません"));
            }
            if let Expr::MethodCall { args, .. } = &mut e {
                *args = fixed;
            }
            return Ok(e);
        }
        let mut rewrite = |v: &mut Expr| -> Result<()> {
            *v = self.expr(std::mem::replace(v, Expr::Null), env, out, false)?;
            Ok(())
        };
        match &mut e {
            Expr::Variable { name, .. } => *name = env.name(name),
            Expr::Assign { name, value } => {
                rewrite(value)?;
                *name = env.name(name);
            }
            Expr::Field { object, .. } => rewrite(object)?,
            Expr::MethodCall { receiver, args, .. } => {
                rewrite(receiver)?;
                for a in args {
                    rewrite(a)?
                }
            }
            Expr::Binary { left, right, .. } => {
                rewrite(left)?;
                rewrite(right)?
            }
            Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } => {
                rewrite(cond)?;
                let mut branch = vec![];
                let mut yes = env.clone();
                let mut no = env.clone();
                **then_expr = self.expr(*then_expr.clone(), &mut yes, &mut branch, false)?;
                **else_expr = self.expr(*else_expr.clone(), &mut no, &mut branch, false)?;
                if !branch.is_empty() || yes.consumed != env.consumed || no.consumed != env.consumed
                {
                    return Err(err("中断・束縛が必要な三項式は if に分けてください"));
                }
            }
            Expr::Call { args, .. } | Expr::ArrayLit { elements: args } => {
                for a in args {
                    rewrite(a)?
                }
            }
            Expr::Index { object, index } => {
                rewrite(object)?;
                rewrite(index)?
            }
            Expr::IndexAssign {
                object,
                index,
                value,
            } => {
                rewrite(object)?;
                rewrite(index)?;
                rewrite(value)?
            }
            Expr::New {
                struct_fields,
                entries,
                ..
            } => {
                for (a, b) in entries {
                    rewrite(a)?;
                    rewrite(b)?
                }
                for (_, v) in struct_fields {
                    rewrite(v)?
                }
            }
            Expr::AnonStructLit { fields } | Expr::StructLit { fields, .. } => {
                for (_, a) in fields {
                    rewrite(a)?
                }
            }
            _ => {}
        }
        Ok(e)
    }
}
