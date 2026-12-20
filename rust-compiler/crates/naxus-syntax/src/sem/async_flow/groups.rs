use super::*;

impl Lower<'_> {
    pub(super) fn finish_parent(env: &mut Env, out: &mut Vec<Stmt>) {
        if let Some(p) = env.parent.take() {
            let mut pc = 0;
            checkpoints(&mut out[p.start + 1..], p.id, p.index, &mut pc);
            out[p.start] = Resume::Task {
                lane: p.index,
                checkpoints: pc,
            }
            .marker(p.id);
            out.push(Resume::Done { lane: p.index }.marker(p.id));
            out.push(Resume::Join { count: p.index + 1 }.marker(p.id));
        }
    }
    pub(super) fn wait(env: &mut Env, out: &mut Vec<Stmt>, name: &str) {
        if let Some(p) = &mut env.parent
            && let Some(i) = p.waits.remove(name)
        {
            out.push(resume::pending_wait(i));
        }
    }
    pub(super) fn join(&mut self, env: &mut Env, out: &mut Vec<Stmt>) -> Result<()> {
        let mut jobs = vec![];
        for (name, v, spawn) in std::mem::take(&mut env.pending) {
            if spawn {
                jobs.push((name, v))
            } else {
                env.pending.push((name, v, false))
            }
        }
        if jobs.is_empty() {
            return Ok(());
        }
        let results = self.schedule(jobs, env, out, true)?;
        for (name, v) in results {
            env.consumed.insert(name.clone());
            env.ready.insert(name, v);
        }
        Ok(())
    }

    // Uniform suspension points allow a dynamic FIFO to be represented
    // by two loop indices (round, item). Only the result List is allocated.
    pub(super) fn mapped(
        &mut self,
        group: &Expr,
        env: &mut Env,
        out: &mut Vec<Stmt>,
    ) -> Result<Option<Expr>> {
        let Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        } = group
        else {
            return Ok(None);
        };
        if method != "map" {
            return Ok(None);
        }
        let bad = || {
            err(
                "Task.all には list.map(x => this.method(x)) とスカラー型の Future を指定してください",
            )
        };
        let [
            Expr::Arrow {
                params,
                body,
                is_async: false,
            },
        ] = args.as_slice()
        else {
            return Err(bad());
        };
        let [param] = params.as_slice() else {
            return Err(bad());
        };
        let [
            Stmt::Return(
                call @ Expr::MethodCall {
                    receiver: owner,
                    args,
                    ..
                },
            ),
        ] = body.stmts.as_slice()
        else {
            return Err(bad());
        };
        if !matches!(**owner, Expr::This)
            || !matches!(args.as_slice(),[Expr::Variable{name,..}] if name==&param.name)
        {
            return Err(bad());
        }
        let Some(m) = self.method(call) else {
            return Err(bad());
        };
        let [input] = m.params.as_slice() else {
            return Err(bad());
        };
        let scalar = |t: &str| matches!(t, "int" | "double" | "boolean");
        let result = async_result(&m);
        if self.group
            || !m.is_async
            || !m.decorators.is_empty()
            || !self.class.decorators.is_empty()
            || !scalar(result)
            || !scalar(&input.type_name)
            || (!param.type_name.is_empty() && param.type_name != input.type_name)
            || !matches!(**receiver, Expr::Variable { .. })
        {
            return Err(bad());
        }
        let mut access = HashMap::new();
        provider_access(
            self.di,
            self.class,
            &m.body.stmts,
            &mut HashSet::new(),
            &mut access,
        );
        if access.values().any(|write| *write) {
            return Err(err("変更可能な DI Provider が競合しています"));
        }
        let list = self.expr(*receiver.clone(), env, out, false)?;
        let length = self.save(out, method_call(list.clone(), "length", vec![]), None);
        let output = self.save(
            out,
            Expr::New {
                type_name: "List".into(),
                type_args: vec![result.into()],
                region: None,
                entries: vec![],
                struct_fields: vec![],
                field_map: None,
                span: None,
            },
            None,
        );
        if needs_frames(&m.body) {
            self.dynamic_group(&m, list, length, Some(output.clone()), None, out)?;
            return Ok(Some(output));
        }
        let mut stmts = m.body.stmts.clone();
        let Some(Stmt::Return(value)) = stmts.pop() else {
            return Err(bad());
        };
        let mut phases = stmts.split(is_yield).peekable();
        while let Some(phase) = phases.next() {
            let last = phases.peek().is_none();
            if phase.is_empty() && !last {
                continue;
            }
            let mut raw = phase.to_vec();
            if last {
                raw.push(Stmt::Expr(method_call(
                    output.clone(),
                    "add",
                    vec![value.clone()],
                )));
            }
            let index = self.fresh();
            let mut lane = vec![];
            let arg = Expr::Index {
                object: Box::new(list.clone()),
                index: Box::new(var(&index)),
            };
            let mut scope = self.arguments(&m.params, vec![arg], &mut Env::default(), &mut lane)?;
            self.inline_block(&mut block(raw), &mut scope, &mut lane)?;
            out.push(Stmt::For {
                init: Some(Box::new(bind(index.clone(), Expr::Int(0), None))),
                cond: Some(Expr::Binary {
                    op: "<".into(),
                    left: Box::new(var(&index)),
                    right: Box::new(length.clone()),
                }),
                step: Some(Expr::Assign {
                    name: index.clone(),
                    value: Box::new(Expr::Binary {
                        op: "+".into(),
                        left: Box::new(var(&index)),
                        right: Box::new(Expr::Int(1)),
                    }),
                }),
                body: block(lane),
            });
        }
        Ok(Some(output))
    }
    pub(super) fn dynamic_group(
        &mut self,
        m: &MethodDecl,
        list: Expr,
        length: Expr,
        output: Option<Expr>,
        receiver: Option<(&reactive::Site, bool)>,
        out: &mut Vec<Stmt>,
    ) -> Result<()> {
        if !(m.body.stmts.iter().all(safe_inline) || can_branch(m)) {
            return Err(err("可変長 Task の中断位置を展開できません"));
        }
        if let Some(output) = &output {
            let zero = match async_result(m) {
                "int" => Expr::Int(0),
                "boolean" => Expr::Bool(false),
                "double" => Expr::Number(0.0),
                _ => return Err(err("可変長 Task の結果型が必要です")),
            };
            // Reserve result positions in input order. Completion order can differ.
            let i = self.fresh();
            out.push(Stmt::For {
                init: Some(Box::new(bind(i.clone(), Expr::Int(0), None))),
                cond: Some(Expr::Binary {
                    op: "<".into(),
                    left: Box::new(var(&i)),
                    right: Box::new(length.clone()),
                }),
                step: Some(Expr::Assign {
                    name: i.clone(),
                    value: Box::new(Expr::Binary {
                        op: "+".into(),
                        left: Box::new(var(&i)),
                        right: Box::new(Expr::Int(1)),
                    }),
                }),
                body: block(vec![Stmt::Expr(method_call(
                    output.clone(),
                    "add",
                    vec![zero],
                ))]),
            });
        }
        self.serial += 1;
        let id = self.serial;
        let lane = Expr::Call {
            callee: resume::LANE.into(),
            args: vec![Expr::Int(id as i64)],
        };
        let pool = receiver;
        let arg = if pool.is_some() {
            Expr::Call {
                callee: resume::INPUT.into(),
                args: vec![Expr::Int(id as i64)],
            }
        } else {
            Expr::Index {
                object: Box::new(list.clone()),
                index: Box::new(lane.clone()),
            }
        };
        let mut body = vec![];
        let f = Closure {
            params: m.params.clone(),
            body: m.body.clone(),
            captures: HashMap::new(),
            result: async_result(m).into(),
            is_async: true,
        };
        self.group = true;
        self.dynamic = true;
        let value = self.invoke(f, vec![arg], &mut Env::default(), &mut body)?;
        if let Some((site, true)) = receiver {
            body.push(self.deliver(site, value, &mut Env::default())?);
        } else if let Some(output) = output {
            body.push(Stmt::Expr(Expr::IndexAssign {
                object: Box::new(output),
                index: Box::new(lane),
                value: Box::new(value),
            }));
        }
        self.dynamic = false;
        self.group = false;
        let mut body = block(body);
        let mut pc = 0;
        checkpoints(&mut body.stmts, id, 0, &mut pc);
        let mut slots = std::collections::BTreeSet::new();
        let live = crate::sem::liveness::Liveness::analyze(&body);
        collect_slots(&body, &live, &mut slots);
        let mut args = vec![Expr::Int(id as i64), length];
        let mut slots = slots.into_iter().collect::<Vec<_>>();
        slots.sort_by_key(|s| s[5..].parse::<usize>().unwrap());
        if let Some((site, _)) = pool {
            let Expr::ArrayLit { elements } = list else {
                unreachable!()
            };
            args.push(Expr::String(site.queue.as_ref().unwrap().array.clone()));
            args.extend(elements);
            let mut events = false;
            crate::visit::walk_stmts(&body.stmts, &mut |e| {
                events |= matches!(e,Expr::Call{callee,..} if callee=="#event:11")
            });
            args.push(Expr::Bool(events));
        }
        args.extend(slots.into_iter().map(Expr::String));
        out.push(Stmt::Expr(Expr::Call {
            callee: if pool.is_some() {
                resume::POOL
            } else {
                resume::DYNAMIC
            }
            .into(),
            args,
        }));
        out.push(
            Resume::Task {
                lane: 0,
                checkpoints: pc,
            }
            .marker(id),
        );
        out.append(&mut body.stmts);
        if let Some((site, _)) = pool {
            out.push(Stmt::Expr(Expr::Call {
                callee: resume::POOL_DONE.into(),
                args: vec![Expr::Int(id as i64), var(&site.active)],
            }));
        } else {
            out.push(Resume::Complete { lane: 0 }.marker(id));
        }
        out.push(Resume::Join { count: 0 }.marker(id));
        Ok(())
    }
    pub(super) fn all(
        &mut self,
        group: Expr,
        env: &mut Env,
        out: &mut Vec<Stmt>,
    ) -> Result<Vec<(String, Expr)>> {
        let mut jobs: Vec<_> = match group {
            Expr::ArrayLit { elements } => elements
                .into_iter()
                .enumerate()
                .map(|(i, e)| (i.to_string(), e))
                .collect(),
            Expr::AnonStructLit { fields } => fields,
            _ => return Err(err("Task.all には配列またはオブジェクトを指定してください")),
        };
        for (_, job) in &mut jobs {
            if let Expr::Variable { name, .. } = job {
                let i = env
                    .pending
                    .iter()
                    .position(|p| p.0 == *name)
                    .ok_or_else(|| err("未消費の Future が必要です"))?;
                env.consumed.insert(name.clone());
                *job = env.pending.remove(i).1;
            } else {
                if !self.future(job, env) {
                    return Err(err("Task.all の要素は Future にしてください"));
                }
                *job = self.prepare(job.clone(), env, out)?;
            }
        }
        self.schedule(jobs, env, out, false)
    }
}
