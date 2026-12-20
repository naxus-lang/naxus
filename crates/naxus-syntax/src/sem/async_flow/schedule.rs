use super::*;

impl Lower<'_> {
    // Reuse one dispatch body when every local has a scalar representation.
    // Resource owners need independent cleanup paths, handled by schedule.
    fn batch_method(&self, jobs: &[(String, Expr)]) -> Option<MethodDecl> {
        let m = self.method(&jobs[0].1)?;
        let same_method = jobs.iter().all(|(_, e)| {
            let Expr::MethodCall {
                receiver,
                method,
                args,
                type_args,
                ..
            } = e
            else {
                return false;
            };
            matches!(**receiver, Expr::This)
                && method == &m.name
                && args.len() == 1
                && type_args.is_empty()
        });
        if !same_method
            || !self.class.decorators.is_empty()
            || !m.decorators.is_empty()
            || !m.is_async
            || async_result(&m) != "int"
            || m.params.len() != 1
            || m.params[0].type_name != "int"
            || !m.body.stmts.iter().all(safe_inline)
        {
            return None;
        }
        let mut valid = true;
        let mut yields = false;
        crate::visit::walk_stmts(&m.body.stmts, &mut |e| match e {
            Expr::Int(_)
            | Expr::Variable { .. }
            | Expr::Binary { .. }
            | Expr::Bool(_)
            | Expr::Assign { .. } => {}
            _ if await_arg(e).is_some() => {}
            _ if matches!(task(e), Some(("yield", []))) => yields = true,
            Expr::MethodCall {
                receiver, method, ..
            } if matches!(&**receiver,Expr::Variable{name,..} if name=="console")
                && method == "log" => {}
            _ => valid = false,
        });
        (valid && yields).then_some(m)
    }
    pub(super) fn batch(
        &mut self,
        jobs: Vec<(String, Expr)>,
        m: MethodDecl,
        env: &mut Env,
        out: &mut Vec<Stmt>,
    ) -> Result<Vec<(String, Expr)>> {
        let count = jobs.len();
        let mut elements = vec![];
        let mut names = vec![];
        for (name, e) in jobs {
            let Expr::MethodCall { mut args, .. } = e else {
                unreachable!()
            };
            elements.push(args.remove(0));
            names.push(name);
        }
        let buffer = self.save(
            out,
            Expr::ArrayLit { elements },
            Some(TypeRef {
                name: "Array".into(),
                type_args: vec!["int".into(), count.to_string()],
            }),
        );
        // Internal accesses are bounded by the scheduler and never throw.
        let element = |i: Expr| Expr::Call {
            callee: resume::LOAD.into(),
            args: vec![buffer.clone(), i],
        };
        self.serial += 1;
        let id = self.serial;
        let lane = Expr::Call {
            callee: resume::INDEX.into(),
            args: vec![Expr::Int(id as i64)],
        };
        let mut body = vec![];
        let f = Closure {
            result: "int".into(),
            params: m.params,
            body: m.body,
            captures: HashMap::new(),
            is_async: true,
        };
        let v = self.invoke(f, vec![element(lane.clone())], env, &mut body)?;
        let mut pc = 0;
        checkpoints(&mut body, id, 0, &mut pc);
        out.push(
            Resume::Batch {
                width: count,
                checkpoints: pc,
            }
            .marker(id),
        );
        out.push(
            Resume::Task {
                lane: 0,
                checkpoints: pc,
            }
            .marker(id),
        );
        out.append(&mut body);
        out.push(Stmt::Expr(Expr::Call {
            callee: resume::STORE.into(),
            args: vec![buffer.clone(), lane, v],
        }));
        out.push(Resume::Done { lane: 0 }.marker(id));
        out.push(Resume::Join { count }.marker(id));
        Ok(names
            .into_iter()
            .enumerate()
            .map(|(i, name)| (name, self.save(out, element(Expr::Int(i as i64)), None)))
            .collect())
    }
    pub(super) fn schedule(
        &mut self,
        jobs: Vec<(String, Expr)>,
        env: &mut Env,
        out: &mut Vec<Stmt>,
        spawned: bool,
    ) -> Result<Vec<(String, Expr)>> {
        if jobs.is_empty() {
            return Err(err("空の Task.all は使用できません"));
        }
        if self.dynamic {
            return Err(err("可変長 Task の中にはグループを作れません"));
        }
        let nested = std::mem::replace(&mut self.group, true);
        if self.depth > 24 || self.serial > 50000 {
            return Err(err("非同期の再帰展開には対応していません"));
        }
        let mut tasks = vec![];
        let mut results = vec![];
        let mut loans = HashSet::new();
        let mut captures = HashMap::new();
        // Every lane takes the same finite number of empty turns before
        // its first observable action. FIFO order is unchanged by removing
        // those rounds. A waiting parent would make the turns observable.
        let combine = self.combine.take();
        let compact = combine.is_none() && !nested && !spawned && uniform_prefix(self, &jobs);
        if combine.is_none()
            && !nested
            && !spawned
            && !compact
            && (4..=8192).contains(&jobs.len())
            && let Some(m) = self.batch_method(&jobs)
        {
            let values = self.batch(jobs, m, env, out)?;
            self.group = false;
            return Ok(values);
        }
        let parent_loans = spawned.then(|| jobs.iter().map(|(_, job)| job.clone()).collect());
        let concurrent = spawned || jobs.len() > 1;
        let mut providers = HashMap::new();
        for (key, job) in jobs {
            let mut access = HashMap::new();
            let mut seen = HashSet::new();
            provider_access(
                self.di,
                self.class,
                std::slice::from_ref(&Stmt::Expr(job.clone())),
                &mut seen,
                &mut access,
            );
            if let Expr::Call { callee, .. } = &job
                && let Some(f) = env.functions.get(callee)
            {
                provider_access(self.di, self.class, &f.body.stmts, &mut seen, &mut access);
            }
            for (provider, write) in access {
                if let Some(other) = providers.insert(provider.clone(), write)
                    && (other || write)
                {
                    return Err(err(format!(
                        "変更可能な DI Provider {provider} が競合しています"
                    )));
                }
            }
            if let Expr::Call { callee, .. } = &job
                && let Some(f) = env.functions.get(callee)
            {
                let mut uses = HashMap::new();
                crate::visit::walk_stmts(&f.body.stmts, &mut |e| {
                    let (name, write) = match e {
                        Expr::Assign { name, .. } => (name, true),
                        Expr::Variable { name, .. } => (name, false),
                        Expr::MethodCall { receiver, .. }
                        | Expr::IndexAssign {
                            object: receiver, ..
                        } => match &**receiver {
                            Expr::Variable { name, .. } => (name, true),
                            _ => return,
                        },
                        _ => return,
                    };
                    if !f.params.iter().any(|p| p.name == *name)
                        && name != "Task"
                        && name != "console"
                    {
                        *uses.entry(name.clone()).or_insert(false) |= write;
                    }
                });
                for (n, w) in uses {
                    if captures.insert(n.clone(), w).is_some_and(|prev| prev || w) {
                        return Err(err(format!("キャプチャ {n} が競合しています")));
                    }
                }
            }
            let mut body = vec![];
            let prior_signal = self.signal.clone();
            if spawned
                && env.cancellable.contains(&key)
                && let Some(id) = env.signals.get(&key)
            {
                self.signal = Some(id.clone());
                body.push(Stmt::Expr(event(17, vec![id.clone()])));
            }
            let slot = if let Some(mode) = &combine {
                let (flag, race) = match mode {
                    Combine::Race(flag) => (flag.clone(), true),
                    Combine::Settled => (self.save(out, Expr::Int(0), None), false),
                };
                body.push(Stmt::Expr(Expr::Call {
                    callee: if race {
                        "#guard:race".into()
                    } else {
                        "#guard:settle".into()
                    },
                    args: vec![flag.clone()],
                }));
                Some((flag, race))
            } else {
                None
            };
            let value = if let Some(m) = self.method(&job)
                && let Expr::MethodCall { receiver, args, .. } = &job
            {
                for a in args {
                    if let Expr::Variable { name, .. } = a
                        && !name.starts_with("flow.")
                        && !loans.insert(name.clone())
                    {
                        return Err(err("並行処理の借用が競合しています"));
                    }
                }
                let mut suspended = false;
                let mut stateful = false;
                crate::visit::walk_stmts(&m.body.stmts, &mut |e| {
                    suspended |= await_arg(e).is_some();
                    stateful |= matches!(e,Expr::Field{object,..} if matches!(**object,Expr::This));
                });
                let uses_this = matches!(&**receiver, Expr::This);
                let mut calls_this = false;
                crate::visit::walk_stmts(&m.body.stmts, &mut |e| {
                    calls_this |= matches!(e,Expr::MethodCall{receiver,..} if matches!(**receiver,Expr::This));
                });
                let hooks = self
                    .di
                    .decorator_artifacts
                    .method_hooks
                    .get(&(self.class.name.clone(), m.name.clone()));
                let plain =
                    m.decorators.is_empty() && self.class.decorators.is_empty() && hooks.is_none();
                let simple = uses_this
                    && hooks.is_some_and(|layers| {
                        layers.iter().all(|l| {
                            l.error.is_empty()
                                && l.typed_errors.is_empty()
                                && l.before.iter().chain(&l.after).all(|e| {
                                    self.method(e).is_some_and(|h| {
                                        h.return_type_name.as_deref() == Some("void")
                                    })
                                })
                        })
                    })
                    && m.decorators
                        .iter()
                        .chain(&self.class.decorators)
                        .all(|d| d.name == "UseInterceptor");
                if suspended
                    && !compact
                    && (plain || simple)
                    && (!stateful || uses_this)
                    && (!calls_this || uses_this)
                    && (m.body.stmts.iter().all(safe_inline) || (uses_this && can_branch(&m)))
                {
                    let f = Closure {
                        result: async_result(&m).to_owned(),
                        params: m.params,
                        body: m.body,
                        captures: HashMap::new(),
                        is_async: true,
                    };
                    if let Some(layers) = hooks {
                        for layer in layers {
                            body.extend(layer.before.iter().cloned().map(Stmt::Expr));
                        }
                    }
                    let result = self.invoke(f, args.clone(), env, &mut body)?;
                    if let Some(layers) = hooks {
                        for layer in layers.iter().rev() {
                            body.extend(layer.after.iter().cloned().map(Stmt::Expr));
                        }
                    }
                    result
                } else {
                    if concurrent && suspended && !compact {
                        return Err(err(format!(
                            "{} の中断位置や Interceptor を並行実行できません。個別に await してください",
                            m.name
                        )));
                    }
                    let empty = m.return_type_name.as_deref() == Some("Future<void>")
                        || crate::sem::object::block_returns(&m.body).is_empty();
                    let group = self.group;
                    self.group = false;
                    let call = self.expr(job, env, &mut body, true)?;
                    self.group = group;
                    if empty {
                        body.push(Stmt::Expr(call));
                        Expr::Int(0)
                    } else {
                        self.save(&mut body, call, None)
                    }
                }
            } else {
                let v = self.expr(job, env, &mut body, true)?;
                if matches!(&v,Expr::Call{callee,..} if callee==resume::YIELD || callee=="#event:16")
                {
                    body.push(Stmt::Expr(v));
                    Expr::Int(0)
                } else {
                    v
                }
            };
            let value = if let Some((flag, race)) = slot {
                // Materialize each lane before publishing its completion. A failed or
                // cancelled lane may never initialize its result.
                let value = if matches!(&value,Expr::Variable{name,..} if name.starts_with("flow."))
                {
                    value
                } else {
                    self.save(&mut body, value, None)
                };
                if !race && let Expr::Variable { name, .. } = &value {
                    env.errors.insert(name.clone(), flag);
                }
                body.push(Stmt::Expr(Expr::Call {
                    callee: "#guard:end".into(),
                    args: vec![Expr::Int((tasks.len() + 1) as i64)],
                }));
                value
            } else {
                value
            };
            self.signal = prior_signal;
            results.push((key, value));
            tasks.push(body);
        }
        let count = tasks.len();
        let id = self.serial + 1;
        self.serial = id;
        let mut total = 0;
        let mut scheduled = vec![];
        let mut has_inner = false;
        for (i, mut body) in tasks.into_iter().enumerate() {
            let mut pc = 0;
            checkpoints(&mut body, id, i, &mut pc);
            if count == 1 {
                crate::visit::walk_stmts(&body, &mut |e| {
                    has_inner |= matches!(e,Expr::Call{callee,..} if callee==resume::NESTED)
                });
            }
            total += pc;
            scheduled.push((body, pc));
        }
        let scheduled_group =
            combine.is_some() || spawned || (total != 0 && (count > 1 || nested || has_inner));
        if scheduled_group {
            out.push(
                Resume::Group {
                    width: count + usize::from(spawned),
                    spawned: usize::from(spawned),
                }
                .marker(id),
            );
        }
        for (i, (mut body, pc)) in scheduled.into_iter().enumerate() {
            if scheduled_group {
                out.push(
                    Resume::Task {
                        lane: i,
                        checkpoints: pc,
                    }
                    .marker(id),
                );
            } else {
                clear_checkpoints(&mut body);
            }
            out.append(&mut body);
            if scheduled_group {
                out.push(if spawned {
                    Resume::Notify {
                        lane: i,
                        parent: count,
                    }
                    .marker(id)
                } else {
                    Resume::Done { lane: i }.marker(id)
                });
            }
        }
        if let Some(loans) = parent_loans {
            env.parent = Some(Parent {
                id,
                index: count,
                start: out.len(),
                loans,
                waits: results
                    .iter()
                    .enumerate()
                    .map(|(i, (n, _))| (n.clone(), i))
                    .collect(),
            });
            out.push(
                Resume::Task {
                    lane: count,
                    checkpoints: 0,
                }
                .marker(id),
            );
        } else if scheduled_group {
            out.push(Resume::Join { count }.marker(id));
        }
        self.group = nested;
        Ok(results)
    }
}
