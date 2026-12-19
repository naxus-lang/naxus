//! Lexical multicast. A block owns its registration sites. Cloning the lowering
//! environment for a child block inherits the same runtime flags, while sites
//! added in that block disappear on every exit (including throw and return).
use super::*;

#[derive(Clone, Default)]
pub(super) struct Scope {
    sources: HashMap<String, Source>,
    views: HashMap<String, Pipeline>,
    handles: HashMap<String, String>,
    moved: HashSet<String>,
}
#[derive(Clone)]
struct Source {
    item: String,
    closed: String,
    failure: Option<(String, String)>,
    capacity: Option<usize>,
    sites: Vec<Site>,
}
#[derive(Clone)]
struct Pipeline {
    source: String,
    inputs: Vec<(String, String)>,
    latest: bool,
    batch: Option<(Closure, i64)>,
    timing: Option<(bool, i64)>,
    ops: Vec<Op>,
}
#[derive(Clone)]
enum Op {
    Map(Closure),
    Await(Closure),
    Filter(Closure),
    Take(i64),
    Distinct,
}
#[derive(Clone)]
pub(super) struct Site {
    pub(super) queue: Option<buffer::Buffer>,
    pub(super) stream: bool,
    pub(super) active: String,
    timing: Option<Timing>,
    borrowed: bool,
    terminals: Vec<String>,
    latest: Vec<(String, String, String)>,
    index: usize,
    distinct: Option<(String, String)>,
    next: Option<Closure>,
    complete: Option<Closure>,
    error: Option<Closure>,
    pipeline: Vec<(Op, Option<String>)>,
}

pub(super) fn moved_outer(parent: Option<&Scope>, child: &Env) -> bool {
    matches!((parent, child.reactive.as_deref()), (Some(a), Some(b))
        if a.handles.keys().any(|n| b.moved.contains(n)))
}

pub(super) fn assign(name: &str, value: Expr) -> Stmt {
    Stmt::Expr(Expr::Assign {
        name: name.into(),
        value: Box::new(value),
    })
}
pub(super) fn binary(a: Expr, op: &str, b: Expr) -> Expr {
    Expr::Binary {
        left: Box::new(a),
        op: op.into(),
        right: Box::new(b),
    }
}
pub(super) fn guard(cond: Expr, body: Vec<Stmt>) -> Stmt {
    Stmt::If {
        cond,
        then_branch: block(body),
        else_branch: None,
    }
}
fn open(closed: &str) -> Expr {
    binary(var(closed), "==", Expr::Bool(false))
}
fn variable(e: &Expr) -> Option<&str> {
    if let Expr::Variable { name, .. } = e {
        Some(name)
    } else {
        None
    }
}
fn scalar_default(t: &str) -> Result<Expr> {
    Ok(match t {
        "int" => Expr::Int(0),
        "boolean" => Expr::Bool(false),
        "double" => Expr::Number(0.),
        "string" => Expr::String(String::new()),
        _ => {
            return Err(err(
                "Subject の要素型は int, double, boolean, string に対応します",
            ));
        }
    })
}
fn raise(code: &str) -> Stmt {
    Stmt::Throw(Expr::New {
        type_name: "ReactiveError".into(),
        type_args: vec![],
        region: None,
        entries: vec![],
        struct_fields: vec![("code".into(), var(code))],
        field_map: None,
        span: None,
    })
}
impl Scope {
    pub(super) fn cancel_since(&self, start: usize, out: &mut Vec<Stmt>) {
        let mut frames = self
            .sources
            .values()
            .flat_map(|s| &s.sites)
            .filter_map(|s| s.queue.as_ref())
            .filter(|q| {
                q.job.is_some()
                    && q.array
                        .strip_prefix("flow.")
                        .and_then(|n| n.parse::<usize>().ok())
                        .is_some_and(|n| n > start)
            })
            .collect::<Vec<_>>();
        frames.sort_by_key(|q| &q.array);
        frames.dedup_by_key(|q| &q.array);
        out.extend(frames.into_iter().map(|q| q.cancel()));
    }
    fn contains(&self, n: &str) -> bool {
        self.sources.contains_key(n)
            || self.views.contains_key(n)
            || self.handles.contains_key(n)
            || self.moved.contains(n)
    }
    fn view(&self, n: &str) -> Option<Pipeline> {
        self.views.get(n).cloned().or_else(|| {
            self.sources.contains_key(n).then(|| Pipeline {
                source: n.into(),
                inputs: vec![("0".into(), n.into())],
                latest: false,
                timing: None,
                batch: None,
                ops: vec![],
            })
        })
    }
}
impl Lower<'_> {
    pub(super) fn flag(&mut self, out: &mut Vec<Stmt>, init: Expr) -> String {
        let key = self.fresh();
        out.push(bind(key.clone(), init, None));
        key
    }
    pub(super) fn reactive_stmt(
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
                    && let Some(q) = r
                        .sources
                        .values()
                        .flat_map(|s| &s.sites)
                        .find(|s| s.active == *key)
                        .and_then(|s| s.queue.as_ref())
                {
                    if q.job.is_some() {
                        out.push(q.cancel());
                    }
                    out.push(assign(&q.count, Expr::Int(0)));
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
                trailing,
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
    fn pipeline(&mut self, e: &Expr, env: &Env, out: &mut Vec<Stmt>) -> Result<Option<Pipeline>> {
        if let Some(n) = variable(e) {
            return Ok(env.reactive.as_ref().unwrap().view(n));
        }
        let Expr::MethodCall {
            receiver,
            method,
            args,
            type_args,
            ..
        } = e
        else {
            return Ok(None);
        };
        if variable(receiver) == Some("Observable")
            && matches!(method.as_str(), "merge" | "combineLatest")
            && type_args.is_empty()
        {
            let latest = method == "combineLatest";
            let pairs = match args.as_slice() {
                [Expr::AnonStructLit { fields }] if latest => fields.clone(),
                [Expr::ArrayLit { elements }] => elements
                    .iter()
                    .enumerate()
                    .map(|(i, e)| (i.to_string(), e.clone()))
                    .collect(),
                values if !latest => values
                    .iter()
                    .enumerate()
                    .map(|(i, e)| (i.to_string(), e.clone()))
                    .collect(),
                _ => {
                    return Err(err(
                        "combineLatest には配列または名前付き入力を指定してください",
                    ));
                }
            };
            let r = env.reactive.as_ref().unwrap();
            let mut inputs = vec![];
            let mut names = HashSet::new();
            let mut labels = HashSet::new();
            let mut item = None;
            for (label, v) in pairs {
                let p = variable(&v)
                    .and_then(|n| r.view(n))
                    .ok_or_else(|| err("直接の発行元または購読専用ビューが必要です"))?;
                let t = &r.sources[&p.source].item;
                if p.batch.is_some()
                    || p.timing.is_some()
                    || !p.ops.is_empty()
                    || p.inputs.len() != 1
                    || !names.insert(p.source.clone())
                    || !labels.insert(label.clone())
                    || (!latest && item.is_some_and(|prev| prev != t))
                {
                    return Err(err("合成入力の型または重複を確認してください"));
                }
                item = Some(t);
                inputs.push((label, p.source));
            }
            if inputs.is_empty() {
                return Err(err("合成入力を指定してください"));
            }
            return Ok(Some(Pipeline {
                source: inputs[0].1.clone(),
                inputs,
                latest,
                timing: None,
                batch: None,
                ops: vec![],
            }));
        }
        let Some(mut pipe) = self.pipeline(receiver, env, out)? else {
            return Ok(None);
        };
        if pipe.latest && method != "take" {
            return Err(err("combineLatest 直後は take と subscribe に対応します"));
        }
        if !type_args.is_empty() {
            return Err(err("演算子の型引数は推論されます"));
        }
        if pipe.timing.is_some()
            && matches!(method.as_str(), "mergeMap" | "switchMap" | "concatMap")
        {
            return Err(err("時間演算子の後は同期演算子に限ります"));
        }
        match (method.as_str(), args.as_slice()) {
            ("asObservable", [])
                if variable(receiver)
                    .is_some_and(|n| env.reactive.as_ref().unwrap().sources.contains_key(n)) => {}
            ("debounce" | "throttle", [Expr::Int(ms)])
                if (0..=2147483647).contains(ms)
                    && pipe.ops.is_empty()
                    && pipe.timing.is_none()
                    && pipe.batch.is_none() =>
            {
                self.require_async()?;
                pipe.timing = Some((method == "debounce", *ms));
            }
            ("switchMap", [arg]) if pipe.ops.is_empty() && pipe.batch.is_none() => {
                self.require_async()?;
                pipe.batch = Some((self.future_callback(arg, env, out)?, -1));
            }
            ("mergeMap", [arg, Expr::Int(width)])
                if (2..=1024).contains(width) && pipe.ops.is_empty() && pipe.batch.is_none() =>
            {
                self.require_async()?;
                pipe.batch = Some((self.future_callback(arg, env, out)?, *width));
            }
            ("concatMap", [arg]) | ("mergeMap", [arg]) | ("mergeMap", [arg, Expr::Int(1)]) => {
                self.require_async()?;
                pipe.ops
                    .push(Op::Await(self.future_callback(arg, env, out)?));
            }
            ("map" | "filter", [arg]) => {
                let f = self.freeze(arg, env, out, 1, 1)?;
                if !matches!(f.body.stmts.last(), Some(Stmt::Return(_))) {
                    return Err(err("演算子には値を返す関数が必要です"));
                }
                pipe.ops.push(if method == "map" {
                    Op::Map(f)
                } else {
                    Op::Filter(f)
                })
            }
            ("distinctUntilChanged", []) if pipe.ops.is_empty() => pipe.ops.push(Op::Distinct),

            ("take", [Expr::Int(n)]) if *n >= 0 => pipe.ops.push(Op::Take(*n)),
            _ => {
                return Err(err(format!(
                    "Observable の操作または引数が不正です: {method}"
                )));
            }
        }
        Ok(Some(pipe))
    }

    // A rendezvous has no pending queue. Each inner Future is consumed before
    // the producer can emit another item, so no borrowed input crosses a task.
    fn future_callback(&mut self, e: &Expr, env: &Env, out: &mut Vec<Stmt>) -> Result<Closure> {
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

    fn freeze(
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
    fn check_projection(&self, f: &Closure, item: &str) -> Result<()> {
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
    fn observer(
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

    fn fail_site(&mut self, site: &Site, code: &str, missing: &str) -> Result<Vec<Stmt>> {
        let mut body = vec![assign(&site.active, Expr::Bool(false))];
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

    fn finish_site(&mut self, site: &Site) -> Result<Vec<Stmt>> {
        let mut body = vec![assign(&site.active, Expr::Bool(false))];
        if let Some(f) = &site.complete {
            self.observer(f, None, &site.active, site.borrowed, &mut body)?;
        }
        Ok(body)
    }

    pub(super) fn deliver(&mut self, site: &Site, mut v: Expr, env: &mut Env) -> Result<Stmt> {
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
}

#[derive(Clone)]
struct Timing {
    trailing: bool,
    ns: i64,
    deadline: String,
    value: String,
}

impl Lower<'_> {
    // Time advances on the existing cooperative executor. Check the previous
    // deadline before replacing the pending value, including after other awaits.
    fn tick(&mut self, site: &Site, input: Expr, env: &mut Env, out: &mut Vec<Stmt>) -> Result<()> {
        let t = site.timing.as_ref().unwrap();
        let mut body = vec![];
        let now = self.save(&mut body, event(35, vec![]), None);
        let due = binary(now.clone(), ">=", var(&t.deadline));
        let update = assign(&t.deadline, binary(now, "+", Expr::Int(t.ns)));
        if t.trailing {
            let emit = self.deliver(site, var(&t.value), env)?;
            body.push(guard(
                due,
                vec![guard(
                    binary(var(&t.deadline), "!=", Expr::Int(0)),
                    vec![emit],
                )],
            ));
            body.push(assign(&t.value, input));
            body.push(update);
        } else {
            body.push(guard(due, vec![update, self.deliver(site, input, env)?]));
        }
        out.push(guard(var(&site.active), body));
        Ok(())
    }
    fn finish_timer(
        &mut self,
        site: &Site,
        env: &mut Env,
        out: &mut Vec<Stmt>,
        wait: bool,
    ) -> Result<()> {
        let Some(t) = site.timing.as_ref().filter(|t| t.trailing) else {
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
        body.push(assign(&t.deadline, Expr::Int(0)));
        body.push(self.deliver(site, var(&t.value), env)?);
        out.push(guard(
            var(&site.active),
            vec![guard(binary(var(&t.deadline), "!=", Expr::Int(0)), body)],
        ));
        Ok(())
    }

    pub(super) fn consume_events(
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
