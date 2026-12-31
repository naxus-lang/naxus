use super::*;

impl Lower<'_> {
    pub(super) fn fail_site(
        &mut self,
        site: &Site,
        code: &str,
        missing: &str,
    ) -> Result<Vec<Stmt>> {
        let mut body = vec![assign(&site.active, Expr::Bool(false))];
        if let Some(pending) = site.timing.as_ref().and_then(|t| t.pending.as_ref()) {
            body.push(assign(pending, Expr::Bool(false)));
        }
        if let Some(q) = site.queue.as_ref().filter(|q| q.batch()) {
            body.push(q.cancel());
        }
        if let Some(f) = &site.error {
            self.observer(
                f,
                Some(Expr::AnonStructLit {
                    fields: vec![("code".into(), var(code))],
                }),
                &site.active,
                false,
                &mut body,
            )?;
        } else {
            body.push(assign(missing, Expr::Bool(true)))
        }
        Ok(body)
    }

    pub(super) fn finish_site(&mut self, site: &Site) -> Result<Vec<Stmt>> {
        let mut body = vec![assign(&site.active, Expr::Bool(false))];
        if let Some(f) = &site.complete {
            self.observer(f, None, &site.active, site.borrowed, &mut body)?;
        }
        Ok(body)
    }

    pub(in crate::sem::async_flow) fn deliver(
        &mut self,
        site: &Site,
        mut v: Expr,
        env: &mut Env,
    ) -> Result<Stmt> {
        let mut body = vec![];
        let mut layers = vec![];
        if !site.latest.is_empty() {
            let (_, value, seen) = &site.latest[site.index];
            body.push(assign(value, v));
            body.push(assign(seen, Expr::Bool(true)));
            for (_, _, ready) in &site.latest {
                layers.push((std::mem::take(&mut body), Some(var(ready)), None))
            }
            v = Expr::AnonStructLit {
                fields: site
                    .latest
                    .iter()
                    .map(|(k, n, _)| (k.clone(), var(n)))
                    .collect(),
            };
        }
        for (op, count) in &site.pipeline {
            match op {
                Op::Map(f) | Op::Await(f) => v = self.invoke(f.clone(), vec![v], env, &mut body)?,
                Op::Filter(f) => {
                    let cond = self.invoke(f.clone(), vec![v.clone()], env, &mut body)?;
                    layers.push((std::mem::take(&mut body), Some(cond), None));
                }
                Op::Distinct => {
                    let (last, seen) = site.distinct.as_ref().unwrap();
                    let changed = self.flag(&mut body, Expr::Bool(true));
                    body.push(guard(
                        var(seen),
                        vec![assign(&changed, binary(var(last), "!=", v.clone()))],
                    ));
                    layers.push((std::mem::take(&mut body), Some(var(&changed)), None));
                    body.push(assign(last, v.clone()));
                    body.push(assign(seen, Expr::Bool(true)));
                }
                Op::Take(_) => {
                    let n = count.as_ref().unwrap();
                    body.push(assign(n, binary(var(n), "-", Expr::Int(1))));
                    layers.push((std::mem::take(&mut body), None, Some(n)));
                }
            }
        }
        if let Some(f) = &site.next {
            self.observer(f, Some(v), &site.active, site.borrowed, &mut body)?;
        }
        for (mut outer, cond, count) in layers.into_iter().rev() {
            if let Some(test) = cond {
                outer.push(guard(test, body));
            } else if let Some(n) = count {
                outer.extend(body);
                outer.push(guard(
                    var(&site.active),
                    vec![guard(
                        binary(var(n), "==", Expr::Int(0)),
                        self.finish_site(site)?,
                    )],
                ));
            }
            body = outer;
        }
        Ok(guard(var(&site.active), body))
    }
    // Time advances on the existing cooperative executor. Check the previous
    // deadline before replacing the pending value, including after other awaits.
    pub(super) fn tick(
        &mut self,
        site: &Site,
        input: Expr,
        env: &mut Env,
        out: &mut Vec<Stmt>,
    ) -> Result<()> {
        let t = site.timing.as_ref().unwrap();
        let mut body = vec![];
        let now = self.save(&mut body, event(35, vec![]), None);
        let due = binary(now.clone(), ">=", var(&t.deadline));
        let update = assign(&t.deadline, binary(now, "+", Expr::Int(t.ns)));
        if let Some(pending) = &t.pending {
            let emit = self.deliver(site, var(&t.value), env)?;
            let flush = vec![assign(pending, Expr::Bool(false)), emit];
            body.push(guard(var(pending), vec![guard(due, flush)]));
            let replace = vec![
                assign(&t.value, input),
                update,
                assign(pending, Expr::Bool(true)),
            ];
            body.push(guard(var(&site.active), replace));
        } else {
            body.push(guard(due, vec![update, self.deliver(site, input, env)?]));
        }
        out.push(guard(var(&site.active), body));
        Ok(())
    }
    pub(super) fn finish_timer(
        &mut self,
        site: &Site,
        env: &mut Env,
        out: &mut Vec<Stmt>,
        wait: bool,
    ) -> Result<()> {
        let Some(t) = site.timing.as_ref() else {
            return Ok(());
        };
        let Some(pending) = &t.pending else {
            return Ok(());
        };
        let mut body = vec![];
        if wait {
            let left = self.save(
                &mut body,
                binary(var(&t.deadline), "-", event(35, vec![])),
                None,
            );
            let mut sleep = vec![];
            let ms = binary(
                binary(left.clone(), "+", Expr::Int(999999)),
                "/",
                Expr::Int(1000000),
            );
            let id = self.submit(1, ms, Expr::Int(0), vec![], &mut sleep);
            sleep.push(Stmt::Expr(event(16, vec![id])));
            body.push(guard(binary(left, ">", Expr::Int(0)), sleep));
        }
        body.push(assign(pending, Expr::Bool(false)));
        body.push(self.deliver(site, var(&t.value), env)?);
        out.push(guard(
            var(&site.active),
            vec![guard(var(pending), body)],
        ));
        Ok(())
    }

    pub(in crate::sem::async_flow) fn consume_events(
        &mut self,
        name: &str,
        src: &Expr,
        body: &Block,
        env: &Env,
        out: &mut Vec<Stmt>,
    ) -> Result<bool> {
        let (Some(r), Some(n)) = (&env.reactive, variable(src)) else {
            return Ok(false);
        };
        let Some(key) = r.handles.get(n) else {
            return Ok(false);
        };
        let Some(site) = r
            .sources
            .values()
            .flat_map(|s| &s.sites)
            .find(|s| s.active == *key && s.stream)
        else {
            return Err(err("toAsyncStream の結果が必要です"));
        };
        self.require_async()?;
        let q = site.queue.as_ref().unwrap();
        let mut sub = env.clone();
        let local = self.fresh();
        sub.renames.insert(name.to_owned(), local.clone());
        sub.hints.insert(name.to_owned(), "int".into());
        let mut block_body = body.clone();
        self.block(&mut block_body, &mut sub)?;
        if moved_outer(env.reactive.as_deref(), &sub) {
            return Err(err("外側の購読は移動できません"));
        }
        let mut steps = vec![
            bind(
                local,
                Expr::Index {
                    object: Box::new(var(&q.array)),
                    index: Box::new(var(&q.start)),
                },
                None,
            ),
            q.advance(),
            assign(&q.count, binary(var(&q.count), "-", Expr::Int(1))),
        ];
        steps.extend(block_body.stmts);
        let mut loop_body = block(vec![Stmt::For {
            init: None,
            cond: Some(binary(var(&q.count), ">", Expr::Int(0))),
            step: None,
            body: block(steps),
        }]);
        let running = self.fresh();
        if guard_returns(&mut loop_body, "", &running)? {
            out.push(bind(running, Expr::Bool(true), None));
        }
        out.extend(loop_body.stmts);
        Ok(true)
    }
}
