use super::*;

impl Lower<'_> {
    pub(in crate::sem::async_flow) fn reactive_stmt(
        &mut self,
        stmt: &Stmt,
        env: &mut Env,
        out: &mut Vec<Stmt>,
    ) -> Result<bool> {
        let (name, ann, e) = match stmt {
            Stmt::Let {
                name,
                type_ann,
                init: Some(e),
            } => (Some(name.as_str()), type_ann.as_ref(), e),
            Stmt::Expr(e) => (None, None, e),
            _ => return Ok(false),
        };
        // The scope body runs on the publisher's thread. Leave the worker
        // closures intact for M21 to enforce transfer and borrowing rules.
        if env.reactive.is_some()
            && name.is_none()
            && let Expr::MethodCall {
                receiver, method, ..
            } = e
            && variable(receiver) == Some("Thread")
            && method == "scope"
        {
            let mut scope = e.clone();
            if let Expr::MethodCall { args, .. } = &mut scope
                && let [Expr::Arrow { body, .. }] = args.as_mut_slice()
            {
                self.child(body, env)?;
                out.push(Stmt::Expr(scope));
                return Ok(true);
            }
        }
        let awaited = await_arg(e);
        let e = awaited.unwrap_or(e);
        if awaited.is_some()
            && !matches!(e,Expr::MethodCall{method,..} if matches!(method.as_str(),"nextAsync"|"join"|"unsubscribeAsync"))
        {
            return Ok(false);
        }
        let ctor = match e {
            Expr::Call { callee, args } if callee.starts_with("#subject:") && !args.is_empty() => {
                return Err(err("arena 指定は共有 Provider 専用です"));
            }
            Expr::Call { callee, .. } => callee.strip_prefix("#subject:").map(|t| (t, None)),
            Expr::MethodCall {
                receiver,
                method,
                type_args,
                args,
                ..
            } if variable(receiver) == Some("Subject") && method == "fixed" => {
                let ([item], [Expr::Int(n)]) = (type_args.as_slice(), args.as_slice()) else {
                    return Err(err("Subject.fixed<T>(件数) を指定してください"));
                };
                if *n <= 0 {
                    return Err(err("購読容量は正の整数が必要です"));
                }
                Some((item.as_str(), Some(*n as usize)))
            }
            _ => None,
        };
        if ctor.is_none() && env.reactive.is_none() {
            return Ok(false);
        }
        if let Some(n) = name
            && env.reactive.as_ref().is_some_and(|r| r.contains(n))
        {
            return Err(err(format!("{n} は宣言済みです")));
        }
        if let Some((item, capacity)) = ctor {
            let n = name.ok_or_else(|| err("Subject は let で所有してください"))?;
            if scalar_default(item).is_err()
                && !matches!(
                    item,
                    "List<int>" | "List<double>" | "List<boolean>" | "List<string>"
                )
                && !self.di.structs.get(item).is_some_and(|s| {
                    !s.is_view && s.type_params.is_empty() && s.variants.is_empty()
                })
            {
                return Err(err(
                    "Subject の要素型はスカラー、文字列、struct、スカラーの List に限定されます",
                ));
            }
            if env.hints.contains_key(n)
                || ann.is_some_and(|a| Some(a) != ty(&format!("Subject<{item}>")).as_ref())
            {
                return Err(err("Subject の宣言または要素型が一致しません"));
            }
            let closed = self.flag(out, Expr::Bool(false));
            let failure=self.di.structs.get("ReactiveError").filter(|s|matches!(s.fields.as_slice(),[f] if f.name=="code"&&f.type_name=="int"&&!f.nullable)&&s.type_params.is_empty()).map(|_|(self.flag(out,Expr::Bool(false)),self.flag(out,Expr::Int(0))));
            env.reactive
                .get_or_insert_with(Default::default)
                .sources
                .insert(
                    n.into(),
                    Source {
                        item: item.into(),
                        capacity,
                        failure,
                        closed,
                        sites: vec![],
                    },
                );
            return Ok(true);
        }
        let r = env.reactive.as_mut().unwrap();
        if let Some(n) = variable(e)
            && let Some(dest) = name
        {
            if r.moved.contains(n) {
                return Err(err("移動済みの Subscription です"));
            }
            if let Some(key) = r.handles.remove(n) {
                if env.hints.contains_key(dest) {
                    return Err(err("移動先は宣言済みです"));
                }
                if ann.is_some_and(|a| Some(a) != ty("Subscription").as_ref()) {
                    return Err(err("Subscription 型が必要です"));
                }
                r.moved.insert(n.into());
                r.handles.insert(dest.into(), key);
                return Ok(true);
            }
            if r.sources.contains_key(n) && ann.is_none() {
                return Err(err("購読専用の Observable<T> を指定してください"));
            }
        }
        if let Expr::MethodCall {
            receiver,
            method,
            args,
            type_args,
            ..
        } = e
            && let Some(n) = variable(receiver)
        {
            if r.moved.contains(n) {
                return Err(err("移動済みの Subscription です"));
            }
            if let Some(key) = r.handles.get(n) {
                if matches!(method.as_str(), "unsubscribe" | "unsubscribeAsync")
                    && let Some(site) = r
                        .sources
                        .values()
                        .flat_map(|s| &s.sites)
                        .find(|s| s.active == *key)
                {
                    if let Some(pending) = site.timing.as_ref().and_then(|t| t.pending.as_ref()) {
                        out.push(assign(pending, Expr::Bool(false)));
                    }
                    if let Some(q) = &site.queue {
                        if q.job.is_some() {
                            out.push(q.cancel());
                        }
                        out.push(assign(&q.count, Expr::Int(0)));
                    }
                }
                if awaited.is_some() && args.is_empty() && type_args.is_empty() && name.is_none() {
                    self.require_async()?;
                    if method == "unsubscribeAsync" {
                        out.push(assign(key, Expr::Bool(false)));
                        return Ok(true);
                    }
                    if method == "join" {
                        let site = r
                            .sources
                            .values()
                            .flat_map(|s| s.sites.iter())
                            .find(|s| s.active == *key)
                            .cloned()
                            .ok_or_else(|| err("自己待機はできません"))?;
                        if site.stream {
                            return Err(err("AsyncStream には for await を使用してください"));
                        }
                        self.finish_timer(&site, env, out, true)?;
                        self.drain(&site, env, out)?;
                        return Ok(true);
                    }
                }
                if method != "unsubscribe"
                    || name.is_some()
                    || !args.is_empty()
                    || !type_args.is_empty()
                {
                    return Err(err("Subscription には unsubscribe() を使用してください"));
                }
                out.push(assign(key, Expr::Bool(false)));
                return Ok(true);
            }
            if method == "nextFrom" && r.sources.contains_key(n) {
                let [channel] = args.as_slice() else {
                    return Err(err("nextFrom には Channel<int> が必要です"));
                };
                if self.asynchronous
                    || name.is_some()
                    || !type_args.is_empty()
                    || r.sources[n].item != "int"
                {
                    return Err(err("nextFrom は同期の Subject<int> に限定されます"));
                }
                let recv = method_call(channel.clone(), "receive", vec![]);
                return self.reactive_stmt(
                    &Stmt::Expr(method_call(var(n), "next", vec![recv])),
                    env,
                    out,
                );
            }
            if matches!(method.as_str(), "next" | "nextAsync" | "complete" | "error")
                && r.view(n).is_some()
            {
                let source = r
                    .sources
                    .get(n)
                    .ok_or_else(|| err("Observable は購読専用です"))?
                    .clone();
                if name.is_some() || !type_args.is_empty() {
                    return Err(err("発行操作は文として使用してください"));
                }
                let mut body = vec![];
                match (method.as_str(), args.as_slice()) {
                    ("next" | "nextAsync", [arg]) => {
                        if method == "nextAsync" {
                            self.require_async()?;
                            if awaited.is_none() {
                                return Err(err("nextAsync には await が必要です"));
                            }
                        } else if source.sites.iter().any(|s| {
                            s.queue.as_ref().is_some_and(|q| q.batch())
                                || s.pipeline.iter().any(|(op, _)| matches!(op, Op::Await(_)))
                                || (s.next.as_ref().is_some_and(|f| f.is_async)
                                    && s.queue.as_ref().is_none_or(|q| q.waits()))
                        }) {
                            return Err(err(
                                "非同期購読には await subject.nextAsync(value) を使用してください",
                            ));
                        }
                        let v = self.expr(arg.clone(), env, out, false)?;
                        let v = if scalar_default(&source.item).is_ok() || variable(&v).is_none() {
                            self.save(out, v, ty(&source.item))
                        } else {
                            out.push(Stmt::Expr(Expr::Call {
                                callee: format!("#rx:borrow:{}", source.item),
                                args: vec![v.clone()],
                            }));
                            v
                        };
                        for site in &source.sites {
                            if site.timing.is_some() {
                                self.tick(site, v.clone(), env, &mut body)?;
                            } else if site.stream {
                                body.push(
                                    site.queue.as_ref().unwrap().push(v.clone(), &site.active),
                                );
                            } else if let Some(q) = &site.queue
                                && q.batch()
                            {
                                self.pump(site, Some(v.clone()), &mut body)?;
                            } else if method == "next"
                                && let Some(q) = &site.queue
                            {
                                body.push(q.push(v.clone(), &site.active));
                            } else {
                                self.drain(site, env, &mut body)?;
                                body.push(self.deliver(site, v.clone(), env)?)
                            }
                        }
                    }
                    ("error", [value]) => {
                        let Some((failed, code)) = &source.failure else {
                            return Err(err(
                                "@naxus/reactive/reactive-error から ReactiveError を import してください",
                            ));
                        };
                        let value = self.expr(value.clone(), env, out, false)?;
                        let error = self.save(out, value, ty("ReactiveError"));
                        body.push(assign(&source.closed, Expr::Bool(true)));
                        body.push(assign(failed, Expr::Bool(true)));
                        body.push(assign(
                            code,
                            Expr::Field {
                                object: Box::new(error),
                                field: "code".into(),
                            },
                        ));
                        let missing = self.flag(&mut body, Expr::Bool(false));
                        for site in &source.sites {
                            body.push(guard(
                                var(&site.active),
                                self.fail_site(site, code, &missing)?,
                            ))
                        }
                        body.push(guard(var(&missing), vec![raise(code)]));
                    }
                    ("complete", []) => {
                        body.push(assign(&source.closed, Expr::Bool(true)));
                        for site in &source.sites {
                            self.finish_timer(site, env, &mut body, false)?;
                            if !site.stream {
                                self.drain(site, env, &mut body)?;
                            }
                            let mut end = self.finish_site(site)?;
                            for flag in &site.terminals {
                                end = vec![guard(var(flag), end)]
                            }
                            body.push(guard(var(&site.active), end))
                        }
                    }
                    _ => return Err(err("next(value) または complete() を指定してください")),
                }
                out.push(guard(open(&source.closed), body));
                return Ok(true);
            }
        }
        let subscription = match e {
            Expr::MethodCall {
                receiver,
                method,
                args,
                type_args,
                ..
            } if matches!(
                method.as_str(),
                "subscribe" | "subscribeAsync" | "toAsyncStream"
            ) && type_args.is_empty() =>
            {
                Some((receiver.as_ref(), args.as_slice()))
            }
            _ => None,
        };
        let Some(pipe) = self.pipeline(subscription.map_or(e, |s| s.0), env, out)? else {
            return Ok(false);
        };
        let source = &env.reactive.as_ref().unwrap().sources[&pipe.source];
        if name.is_some_and(|n| env.hints.contains_key(n)) {
            return Err(err("購読変数は宣言済みです"));
        }
        let Some((_, args)) = subscription else {
            let dest = name.ok_or_else(|| err("Observable は let で束縛してください"))?;
            if let Some(a) = ann
                && (pipe.latest
                    || pipe
                        .ops
                        .iter()
                        .any(|op| matches!(op, Op::Map(_) | Op::Await(_)))
                    || Some(a) != ty(&format!("Observable<{}>", source.item)).as_ref())
            {
                return Err(err(
                    "Observable の型注釈が一致しません。map 後は型推論を使用してください",
                ));
            }
            env.reactive
                .as_mut()
                .unwrap()
                .views
                .insert(dest.into(), pipe);
            return Ok(true);
        };
        let stream = matches!(e,Expr::MethodCall{method,..} if method=="toAsyncStream");
        if ann.is_some_and(|a| {
            Some(a)
                != ty(if stream {
                    "AsyncStream<int>"
                } else {
                    "Subscription"
                })
                .as_ref()
        }) {
            return Err(err("購読の戻り型を確認してください"));
        }
        let mut terminals = vec![];
        let mut latest = vec![];
        let mut failures = vec![];
        for (label, n) in &pipe.inputs {
            let src = &env.reactive.as_ref().unwrap().sources[n];
            if src.capacity.is_some_and(|limit| src.sites.len() >= limit) {
                return Err(err("Subject.fixed の静的な購読容量を超えました"));
            }
            terminals.push(src.closed.clone());
            failures.extend(src.failure.clone());
            if pipe.latest {
                if !matches!(src.item.as_str(), "int" | "double" | "boolean") {
                    return Err(err("combineLatest の保持は数値と boolean に限ります"));
                }
                latest.push((
                    label.clone(),
                    self.flag(out, scalar_default(&src.item)?),
                    self.flag(out, Expr::Bool(false)),
                ));
            }
        }
        let item = source.item.clone();
        let borrowed = scalar_default(&item).is_err();
        let (observer, mut queue) = match args {
            [options] if stream => {
                self.require_async()?;
                let q = self.buffer(options, out)?;
                if name.is_none()
                    || q.waits()
                    || q.width != 1
                    || item != "int"
                    || !pipe.ops.is_empty()
                    || pipe.batch.is_some()
                    || pipe.latest
                    || pipe.timing.is_some()
                {
                    return Err(err(
                        "toAsyncStream は未変換の int、非待機の容量指定と let が必要です",
                    ));
                }
                (options, Some(q))
            }
            _ if stream => return Err(err("toAsyncStream には容量指定が必要です")),
            [observer] => (observer, None),
            [observer, options]
                if matches!(e,Expr::MethodCall{method,..} if method=="subscribeAsync")
                    && item == "int"
                    && pipe.ops.is_empty()
                    && !pipe.latest =>
            {
                (observer, Some(self.buffer(options, out)?))
            }
            _ => return Err(err("バッファ付き購読には未変換の int を指定してください")),
        };
        let (mut next, mut complete, mut error) = (None, None, None);
        if stream {
        } else if matches!(e,Expr::MethodCall{method,..} if method=="subscribeAsync") {
            self.require_async()?;
            next = Some(self.future_callback(observer, env, out)?);
        } else if let Expr::AnonStructLit { fields } = observer {
            for (k, v) in fields {
                match k.as_str() {
                    "next" if next.is_none() => next = Some(self.freeze(v, env, out, 1, 2)?),
                    "error" if error.is_none() && !failures.is_empty() => {
                        error = Some(self.freeze(v, env, out, 1, 1)?)
                    }
                    "complete" if complete.is_none() => {
                        complete = Some(self.freeze(v, env, out, 0, 0)?)
                    }
                    _ => {
                        return Err(err(
                            "Observer の next・complete・error を確認してください。error には ReactiveError の import が必要です",
                        ));
                    }
                }
            }
            if next.is_none() && complete.is_none() && error.is_none() {
                return Err(err("空の Observer です"));
            }
        } else {
            next = Some(self.freeze(observer, env, out, 1, 2)?)
        }
        if borrowed {
            if pipe.ops.iter().any(|op| !matches!(op, Op::Take(_)))
                || next.as_ref().is_some_and(|f| f.is_async)
            {
                return Err(err("借用イベントは同期の subscribe と take に限ります"));
            }
            if let Some(f) = &next {
                self.check_projection(f, &item)?;
            }
        }
        let mut sample_type = item.clone();
        if let Some((f, width)) = &pipe.batch {
            if item != "int"
                || pipe.latest
                || queue.is_some()
                || next.as_ref().is_some_and(|f| f.is_async)
                || pipe.ops.iter().any(|op| matches!(op, Op::Await(_)))
            {
                return Err(err("並行 mergeMap は int 入力と同期購読に限定されます"));
            }
            let options = Expr::AnonStructLit {
                fields: vec![
                    ("capacity".into(), Expr::Int(width.abs())),
                    ("concurrency".into(), Expr::Int(width.abs())),
                    (
                        "overflow".into(),
                        Expr::Field {
                            object: Box::new(var("Overflow")),
                            field: "Wait".into(),
                        },
                    ),
                ],
            };
            let mut q = self.buffer(&options, out)?;
            q.switch = *width < 0;
            self.configure_batch(&mut q, f, true)?;
            sample_type = async_result(&q.job.as_ref().unwrap().0).to_owned();
            queue = Some(q);
        } else if let (Some(q), Some(f)) = (&mut queue, &next) {
            self.configure_batch(q, f, false)?;
        }
        let active = self.flag(out, Expr::Bool(true));

        let timing = if let Some((trailing, ms)) = pipe.timing {
            if !matches!(item.as_str(), "int" | "double" | "boolean")
                || queue.is_some()
                || next.as_ref().is_some_and(|c| c.is_async)
            {
                return Err(err("時間演算子は数値・boolean の同期購読に対応します"));
            }
            Some(Timing {
                pending: trailing.then(|| self.flag(out, Expr::Bool(false))),
                ns: ms * 1000000,
                deadline: self.flag(out, Expr::Int(0)),
                value: self.flag(out, scalar_default(&item)?),
            })
        } else {
            None
        };
        let mut site = Site {
            timing,
            stream,
            queue,
            active: active.clone(),
            borrowed,
            terminals,
            latest,
            index: 0,
            distinct: None,
            next,
            complete,
            error,
            pipeline: vec![],
        };
        let mut empty = false;
        for op in pipe.ops {
            if matches!(op, Op::Distinct) {
                if !matches!(sample_type.as_str(), "int" | "double" | "boolean") {
                    return Err(err("distinctUntilChanged は数値と boolean に対応します"));
                }
                site.distinct = Some((
                    self.flag(out, scalar_default(&sample_type)?),
                    self.flag(out, Expr::Bool(false)),
                ));
            }
            let count = if let Op::Take(n) = op {
                empty |= n == 0;
                Some(self.flag(out, Expr::Int(n)))
            } else {
                None
            };
            site.pipeline.push((op, count));
        }
        if empty {
            out.extend(self.finish_site(&site)?);
        } else {
            for (failed, code) in failures {
                let mut branch = vec![];
                let missing = self.flag(&mut branch, Expr::Bool(false));
                branch.extend(self.fail_site(&site, &code, &missing)?);
                if site.error.is_none() {
                    branch.push(raise(&code));
                }
                out.push(guard(var(&site.active), vec![guard(var(&failed), branch)]));
            }
            let mut ended = self.finish_site(&site)?;
            for flag in &site.terminals {
                ended = vec![guard(var(flag), ended)]
            }
            out.push(guard(var(&site.active), ended));
        }
        // Type-check callbacks even if the source never emits.
        let mut probe = vec![];
        let sample = if borrowed {
            self.save(
                &mut probe,
                Expr::Call {
                    callee: format!("#rx:sample:{item}"),
                    args: vec![],
                },
                None,
            )
        } else {
            scalar_default(&sample_type)?
        };
        probe.push(self.deliver(&site, sample, env)?);
        out.push(guard(
            Expr::Call {
                callee: "#rx:check".into(),
                args: vec![],
            },
            probe,
        ));
        let r = env.reactive.as_mut().unwrap();
        if let Some(n) = name {
            r.handles.insert(n.into(), active);
        }
        for (index, (_, n)) in pipe.inputs.into_iter().enumerate() {
            site.index = index;
            r.sources.get_mut(&n).unwrap().sites.push(site.clone());
        }
        Ok(true)
    }
}
