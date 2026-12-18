//! Specialize lexical closures and bounded async groups before ownership checking.
//! Internal names contain dots, which cannot occur in source identifiers.
use crate::{Diagnostic, ast::*, di::ResolvedDi};
use std::collections::{HashMap, HashSet};
type Result<T> = std::result::Result<T, Diagnostic>;
mod buffer;
mod events;
mod handlers;
mod provider;
mod reactive;
use events::*;
use handlers::HandlerList;
fn err(s: impl Into<String>) -> Diagnostic {
    Diagnostic::new(s)
}
fn var(n: &str) -> Expr {
    Expr::Variable {
        name: n.into(),
        span: None,
    }
}
fn bind(n: String, e: Expr, ty: Option<TypeRef>) -> Stmt {
    Stmt::Let {
        name: n,
        init: Some(e),
        type_ann: ty,
    }
}
fn ty(t: &str) -> Option<TypeRef> {
    if t.is_empty() || t == "void" {
        return None;
    }
    let (name, type_args) = super::types::split_angle_type(t).unwrap_or((t.into(), vec![]));
    Some(TypeRef { name, type_args })
}
fn task(e: &Expr) -> Option<(&str, &[Expr])> {
    if let Expr::MethodCall {
        receiver,
        method,
        args,
        ..
    } = e
        && matches!(&**receiver,Expr::Variable{name,..} if name=="Task")
    {
        Some((method, args))
    } else {
        None
    }
}
fn await_arg(e: &Expr) -> Option<&Expr> {
    if let Expr::Call { callee, args } = e
        && callee == "#await"
    {
        args.first()
    } else {
        None
    }
}
fn marker(tag: &str, nums: &[usize]) -> Stmt {
    Stmt::Expr(Expr::Call {
        callee: format!("#resume:{tag}"),
        args: nums.iter().map(|n| Expr::Int(*n as i64)).collect(),
    })
}
fn template(m: &MethodDecl) -> bool {
    m.return_type_name
        .as_deref()
        .is_some_and(|t| t.starts_with("AsyncStream<") || t.starts_with("List<#fn:"))
        || m.params
            .iter()
            .any(|p| p.type_name.starts_with("#fn:") || p.type_name.starts_with("List<#fn:"))
        || matches!(m.body.stmts.last(), Some(Stmt::Return(Expr::Arrow { .. })))
}
pub(super) fn lower(di: &mut ResolvedDi) -> Result<()> {
    provider::prepare(di)?;
    if !di
        .classes
        .values()
        .any(|c| c.methods.iter().any(|m| m.flow))
    {
        return Ok(());
    }
    let mut changed = Vec::new();
    validate_calls(di)?;
    let needs_calls = di
        .classes
        .values()
        .any(|c| c.methods.iter().any(|m| m.is_async || template(m)));
    for c in di.classes.values() {
        for (i, m) in c.methods.iter().enumerate() {
            if template(m) {
                if m.name == "run" && c.name == "App" {
                    return Err(err("App.run は関数を返せません").located(c, m.span));
                }
                if !m.decorators.is_empty() {
                    return Err(
                        err("関数型テンプレートにはデコレータを指定できません").located(c, m.span)
                    );
                }
                continue;
            }
            if !m.flow && !needs_calls {
                continue;
            }
            if m.is_async {
                let mut forbidden = None;
                crate::visit::walk_stmts(&m.body.stmts, &mut |e| match e {
                    Expr::MethodCall { method, .. }
                        if matches!(
                            method.as_str(),
                            "withLock"
                                | "receive"
                                | "send"
                                | "parallelMap"
                                | "parallelSum"
                                | "parallelCount"
                                | "parallelFilter"
                                | "parallelForEach"
                        ) =>
                    {
                        forbidden = Some("async 内で同期ロック・ブロッキング API は使用できません")
                    }
                    Expr::Call { callee, .. }
                        if di.extern_fns.get(callee).is_some_and(|f| f.c_abi) =>
                    {
                        forbidden = Some("C ABI の呼び出しは同期メソッドに分離してください")
                    }
                    _ => {}
                });
                if let Some(msg) = forbidden {
                    return Err(err(msg).located(c, m.span));
                }
            }
            let mut pass = Lower {
                columns: HashMap::new(),
                combine: None,
                limit: None,
                signal: None,
                dynamic: false,
                group: false,
                di,
                class: c,
                serial: 0,
                depth: 0,
                asynchronous: m.is_async,
                inline: false,
            };
            let mut body = m.body.clone();
            let mut env = Env::default();
            for p in &m.params {
                env.hints.insert(p.name.clone(), p.type_name.clone());
                if p.type_name == "HttpRequest" && di.decorator_artifacts.server.is_some() {
                    // Zero is the implicit, read-only signal of the current request.
                    env.signals
                        .insert(format!("{}.signal", p.name), Expr::Int(0));
                }
                if p.type_name == "AbortSignal" {
                    env.signals.insert(p.name.clone(), var(&p.name));
                }
            }

            if m.is_async
                && ((di.decorator_artifacts.server.is_none()
                    || !di
                        .decorator_artifacts
                        .http_routes
                        .get(&c.name)
                        .is_some_and(|routes| routes.iter().any(|r| r.handler_method == m.name)))
                    && m.decorators
                        .iter()
                        .chain(&c.decorators)
                        .any(|d| d.name == "Transactional")
                    || matches!(m.name.as_str(), "open" | "close")
                        && c.decorators.iter().any(|d| d.name == "Lifecycle"))
            {
                return Err(
                    err("トランザクション・Lifecycle 内では中断できません").located(c, m.span)
                );
            }
            let result = if m.is_async {
                match &m.return_type_name {
                    Some(t) => Some(
                        t.strip_prefix("Future<")
                            .and_then(|s| s.strip_suffix('>'))
                            .ok_or_else(|| {
                                err("async の戻り型には Future<T> を指定してください")
                                    .located(c, m.span)
                            })?
                            .to_owned(),
                    ),
                    None if super::object::block_returns(&m.body).is_empty() => Some("void".into()),
                    None => None,
                }
            } else {
                m.return_type_name.clone()
            };
            pass.block(&mut body, &mut env)
                .map_err(|d| d.located(c, m.span))?;
            changed.push((c.name.clone(), i, body, result));
        }
    }
    for (class, i, body, result) in changed {
        let m = &mut di.classes.get_mut(&class).unwrap().methods[i];
        m.body = body;
        for p in &mut m.params {
            if p.type_name == "AbortSignal" {
                p.type_name = "int".into();
            }
        }

        m.return_type_name = result;
        m.flow = false;
        m.is_async = false;
    }
    for c in di.classes.values_mut() {
        c.methods.retain(|m| !template(m));
    }
    Ok(())
}
#[derive(Clone, Default)]
struct Env {
    reactive: Option<Box<reactive::Scope>>,
    cancellable: HashSet<String>,
    controllers: HashSet<String>,
    settled: HashMap<String, (Expr, Expr, Option<bool>)>,
    errors: HashMap<String, Expr>,
    handlers: HashMap<String, Vec<Closure>>,
    lists: HashMap<String, HandlerList>,
    hints: HashMap<String, String>,
    consumer: Option<(String, String, Block, Option<Box<reactive::Scope>>)>,
    signals: HashMap<String, Expr>,
    streams: HashMap<String, Expr>,
    renames: HashMap<String, String>,
    fields: HashMap<String, HashMap<String, String>>,
    functions: HashMap<String, Closure>,
    pending: Vec<(String, Expr, bool)>,
    consumed: HashSet<String>,
    ready: HashMap<String, Expr>,
    parent: Option<Parent>,
}
#[derive(Clone)]
struct Parent {
    id: usize,
    index: usize,
    start: usize,
    waits: HashMap<String, usize>,
    loans: Vec<Expr>,
}
#[derive(Clone)]
struct Closure {
    params: Vec<MethodParam>,
    body: Block,
    captures: HashMap<String, String>,
    result: String,
    is_async: bool,
}
impl Env {
    fn name(&self, n: &str) -> String {
        self.renames.get(n).cloned().unwrap_or_else(|| n.into())
    }
    fn closure(&self, e: &Expr, signature: &str) -> Result<Closure> {
        let mut f = match e {
            Expr::Arrow {
                params,
                body,
                is_async,
            } => Closure {
                params: params.clone(),
                body: *body.clone(),
                captures: self.renames.clone(),
                result: String::new(),
                is_async: *is_async,
            },
            Expr::Variable { name, .. } => self
                .functions
                .get(name)
                .cloned()
                .ok_or_else(|| err("関数が必要です"))?,
            _ => return Err(err("アロー関数を指定してください")),
        };
        if !signature.is_empty() {
            let (args, ret) = signature
                .strip_prefix("#fn:")
                .and_then(|s| s.split_once("->"))
                .ok_or_else(|| err("関数型が必要です"))?;
            let args: Vec<_> = args.split('|').filter(|s| !s.is_empty()).collect();
            if args.len() != f.params.len() {
                return Err(err("関数型の引数の数が一致しません"));
            }
            for (p, t) in f.params.iter_mut().zip(args) {
                if !p.type_name.is_empty() && p.type_name != t {
                    return Err(err("関数型の引数型が一致しません"));
                }
                p.type_name = t.into();
            }
            if !f.is_async
                && ret.starts_with("Future<")
                && let Some(Stmt::Return(e)) = f.body.stmts.last_mut()
            {
                *e = Expr::Call {
                    callee: "#await".into(),
                    args: vec![std::mem::replace(e, Expr::Null)],
                };
                f.is_async = true;
            }
            if f.is_async != ret.starts_with("Future<") {
                return Err(err("関数の非同期戻り型が一致しません"));
            }
            let ret = ret
                .strip_prefix("Future<")
                .and_then(|s| s.strip_suffix('>'))
                .unwrap_or(ret);
            if !f.result.is_empty() && f.result != ret {
                return Err(err("関数の戻り型が一致しません"));
            }
            f.result = ret.into();
        }
        Ok(f)
    }
}
struct Lower<'a> {
    columns: HashMap<String, Vec<Stmt>>,
    combine: Option<Combine>,
    limit: Option<Expr>,
    signal: Option<Expr>,
    di: &'a ResolvedDi,
    class: &'a ClassDecl,
    serial: usize,
    depth: usize,
    asynchronous: bool,
    inline: bool,
    dynamic: bool,
    group: bool,
}
impl Lower<'_> {
    fn fresh(&mut self) -> String {
        self.serial += 1;
        if self.dynamic {
            format!("lane.{}", self.serial)
        } else {
            format!("flow.{}", self.serial)
        }
    }
    fn save(&mut self, out: &mut Vec<Stmt>, v: Expr, t: Option<TypeRef>) -> Expr {
        let n = self.fresh();
        out.push(bind(n.clone(), v, t));
        var(&n)
    }
    fn method(&self, e: &Expr) -> Option<MethodDecl> {
        let Expr::MethodCall {
            receiver, method, ..
        } = e
        else {
            return None;
        };
        let c = match &**receiver {
            Expr::This => self.class,
            Expr::Field { object, field } if matches!(**object, Expr::This) => {
                let p = self.class.ctor_params.iter().find(|p| p.name == *field)?;
                self.di.classes.get(&p.type_name)?
            }
            _ => return None,
        };
        c.methods.iter().find(|m| m.name == *method).cloned()
    }
    fn block(&mut self, b: &mut Block, env: &mut Env) -> Result<()> {
        let mut stmts = vec![];
        let mut spans = vec![];
        let start = env.pending.len();
        let first_site = self.serial;
        let existing = env.signals.keys().cloned().collect::<HashSet<_>>();
        for stmt in &b.stmts {
            if let Stmt::Expr(Expr::MethodCall {
                receiver, method, ..
            }) = stmt
                && method == "cancel"
                && let Expr::Variable { name, .. } = &**receiver
            {
                env.cancellable.insert(name.clone());
            }
        }

        for (i, stmt) in std::mem::take(&mut b.stmts).into_iter().enumerate() {
            let span = b.spans.get(i).copied().unwrap_or_default();
            self.stmt(stmt, env, &mut stmts)
                .map_err(|d| if d.line.is_none() { d.at(span) } else { d })?;
            spans.resize(stmts.len(), span);
        }
        if env.pending.len() > start {
            if env.pending[start..].iter().any(|(_, _, s)| !*s) {
                return Err(err("Future は await で一度だけ取得してください"));
            }
            self.join(env, &mut stmts)?;
            spans.resize(stmts.len(), b.spans.last().copied().unwrap_or_default());
        }
        Self::finish_parent(env, &mut stmts);
        if !matches!(stmts.last(), Some(Stmt::Return(_) | Stmt::Throw(_))) {
            if let Some(r) = &env.reactive {
                r.cancel_since(first_site, &mut stmts);
            }
            let mut release = env
                .signals
                .iter()
                .filter(|(key, _)| {
                    !existing.contains(*key)
                        && (env.controllers.contains(*key) || env.cancellable.contains(*key))
                })
                .collect::<Vec<_>>();
            release.sort_by_key(|(k, _)| *k);
            for (_, id) in release {
                stmts.push(Stmt::Expr(event(16, vec![id.clone()])));
            }
        }

        spans.resize(stmts.len(), b.spans.last().copied().unwrap_or_default());
        if !self.columns.is_empty() {
            for i in (0..stmts.len()).rev() {
                if let Stmt::Let { name, .. } = &stmts[i]
                    && let Some(fields) = self.columns.remove(name)
                {
                    spans.splice(i..i, std::iter::repeat_n(spans[i], fields.len()));
                    stmts.splice(i..i, fields);
                }
            }
        }
        b.stmts = stmts;
        b.spans = spans;
        Ok(())
    }
    fn child(&mut self, b: &mut Block, env: &Env) -> Result<()> {
        if env.parent.is_some() {
            return Err(err("分岐条件での Task の待機は直前の let に分けてください"));
        }
        let mut sub = env.clone();
        self.block(b, &mut sub)?;
        if reactive::moved_outer(env.reactive.as_deref(), &sub) {
            return Err(err("外側の Subscription を子ブロックで移動できません"));
        }
        if sub.ready.len() != env.ready.len() {
            return Err(err("分岐内で外側の Task は消費できません"));
        }
        if sub.consumed != env.consumed
            && env.pending.iter().any(|(n, _, _)| sub.consumed.contains(n))
        {
            return Err(err("分岐内で外側の Future は消費できません"));
        }
        Ok(())
    }
    fn stmt(&mut self, stmt: Stmt, env: &mut Env, out: &mut Vec<Stmt>) -> Result<()> {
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
    fn unpack(
        &mut self,
        name: String,
        ann: Option<TypeRef>,
        parts: Vec<(String, Expr)>,
        env: &mut Env,
        out: &mut Vec<Stmt>,
    ) -> Result<()> {
        let array = parts.first().is_some_and(|p| p.0 == "0");
        let mut fields = HashMap::new();
        for (key, val) in parts {
            let Expr::Variable { name, .. } = val else {
                return Err(err("値を返す処理を指定してください"));
            };
            if fields.insert(key, name).is_some() {
                return Err(err("フィールドが重複しています"));
            }
        }
        if name == "#array" || name == "#fields" {
            let keys = ann.unwrap().type_args;
            if array != (name == "#array") || (array && keys.len() != fields.len()) {
                return Err(err("分割代入の形または個数が一致しません"));
            }
            for (i, n) in keys.into_iter().enumerate() {
                let k = if array { i.to_string() } else { n.clone() };
                let source = fields
                    .remove(&k)
                    .ok_or_else(|| err(format!("フィールド {k} がありません")))?;
                let target = if self.inline {
                    let t = self.fresh();
                    env.renames.insert(n, t.clone());
                    t
                } else {
                    n
                };
                out.push(bind(target, var(&source), None));
            }
        } else if array {
            return Err(err("配列形式の Task.all は分割代入してください"));
        } else {
            env.fields.insert(name, fields);
        }
        Ok(())
    }
    fn require_async(&self) -> Result<()> {
        if self.asynchronous {
            Ok(())
        } else {
            Err(err(
                "await は async メソッドまたは async アロー関数内で使用してください",
            ))
        }
    }
    fn future(&self, e: &Expr, env: &Env) -> bool {
        matches!(e, Expr::MethodCall{method,receiver,..} if method=="timeout" && self.future(receiver,env))
            || self.method(e).is_some_and(|m| m.is_async)
            || matches!(e,Expr::Call{callee,..} if env.functions.get(callee).is_some_and(|f|f.is_async))
            || matches!(
                task(e),
                Some((
                    "yield"
                        | "all"
                        | "sleep"
                        | "readTextAsync"
                        | "writeTextAsync"
                        | "readSocketAsync"
                        | "writeSocketAsync"
                        | "listenAsync"
                        | "connectAsync"
                        | "acceptAsync"
                        | "connectTlsAsync"
                        | "readBytesAsync"
                        | "writeBytesAsync"
                        | "acceptTlsAsync"
                        | "race",
                    _
                ))
            )
    }
    fn prepare(&mut self, mut job: Expr, env: &mut Env, out: &mut Vec<Stmt>) -> Result<Expr> {
        let params = self.method(&job).map(|m| m.params).or_else(|| {
            if let Expr::Call { callee, .. } = &job {
                env.functions.get(callee).map(|f| f.params.clone())
            } else {
                None
            }
        });
        if let Expr::MethodCall { args, .. } | Expr::Call { args, .. } = &mut job {
            for (i, arg) in args.iter_mut().enumerate() {
                if params
                    .as_ref()
                    .and_then(|p| p.get(i))
                    .is_some_and(|p| p.type_name == "AbortSignal")
                    || signal_id(arg, env).is_some()
                {
                    continue;
                }
                let scalar = params.as_ref().and_then(|ps| ps.get(i)).is_some_and(|p| {
                    matches!(
                        p.type_name.as_str(),
                        "int" | "double" | "boolean" | "i32" | "u32" | "u64" | "f32"
                    )
                });
                if matches!(arg, Expr::Variable { .. }) && !scalar {
                    if let Expr::Variable { name, .. } = arg
                        && env.pending.iter().any(|(_, j, _)| borrowed(j, name))
                    {
                        return Err(err(format!("Future が {name} を借用中です")));
                    }
                    continue;
                }
                let v = self.expr(arg.clone(), env, out, false)?;
                *arg = self.save(out, v, None);
            }
        }
        Ok(job)
    }
    fn arguments(
        &mut self,
        params: &[MethodParam],
        args: Vec<Expr>,
        env: &mut Env,
        out: &mut Vec<Stmt>,
    ) -> Result<Env> {
        if args.len() != params.len() {
            return Err(err("関数の引数の数が一致しません"));
        }
        let mut next = Env::default();
        for (p, arg) in params.iter().zip(args) {
            if p.type_name.starts_with("List<#fn:") {
                let Expr::Variable { name, .. } = arg else {
                    return Err(err("関数リストが必要です"));
                };
                let list = env
                    .lists
                    .get(&name)
                    .ok_or_else(|| err("関数リストが必要です"))?;
                if p.type_name != format!("List<{}>", list.signature) {
                    return Err(err("関数リストの引数型が一致しません"));
                }
                next.lists.insert(p.name.clone(), list.clone());
                continue;
            }
            next.hints.insert(p.name.clone(), p.type_name.clone());
            if p.type_name == "AbortSignal" {
                next.signals.insert(
                    p.name.clone(),
                    signal_id(&arg, env).ok_or_else(|| err("AbortSignal が必要です"))?,
                );
                continue;
            }
            if p.type_name.starts_with("#fn:") {
                next.functions
                    .insert(p.name.clone(), env.closure(&arg, &p.type_name)?);
            } else {
                let v = self.expr(arg, env, out, false)?;
                // Class method arguments are implicit borrows. Do not move a
                // caller's collection into a specialized callback parameter.
                if let Expr::Variable { name, .. } = &v
                    && (p.type_name.starts_with("List<")
                        || p.type_name.starts_with("Map<")
                        || p.type_name.starts_with("Ref<")
                        || p.type_name.starts_with("MutRef<"))
                {
                    next.renames.insert(p.name.clone(), name.clone());
                    continue;
                }
                let n = self.fresh();
                out.push(bind(n.clone(), v, ty(&p.type_name)));
                next.renames.insert(p.name.clone(), n);
            }
        }
        Ok(next)
    }
    fn inline_block(&mut self, b: &mut Block, env: &mut Env, out: &mut Vec<Stmt>) -> Result<()> {
        if self.depth > 32 || self.serial > 50000 {
            return Err(err("関数の再帰展開はできません"));
        }
        if !super::object::block_returns(b).is_empty() {
            return Err(err("アロー関数の return は末尾に置いてください"));
        }
        self.depth += 1;
        let prev = std::mem::replace(&mut self.inline, true);
        self.block(b, env)?;
        self.inline = prev;
        self.depth -= 1;
        out.append(&mut b.stmts);
        Ok(())
    }
    fn invoke(
        &mut self,
        f: Closure,
        args: Vec<Expr>,
        env: &mut Env,
        out: &mut Vec<Stmt>,
    ) -> Result<Expr> {
        if self.depth >= 24 {
            return Err(err("関数の再帰展開はできません"));
        }
        let mut sub = self.arguments(&f.params, args, env, out)?;
        for (k, v) in f.captures {
            sub.renames.entry(k).or_insert(v);
        }
        sub.functions.extend(
            env.functions
                .iter()
                .filter(|(k, _)| !sub.functions.contains_key(*k))
                .map(|(k, v)| (k.clone(), v.clone()))
                .collect::<Vec<_>>(),
        );
        let prev = std::mem::replace(&mut self.asynchronous, f.is_async);
        let mut b = f.body;
        if !terminal_only(&b) {
            let slot = self.fresh();
            let init = match f.result.as_str() {
                "int" => Expr::Int(0),
                "double" => Expr::Number(0.),
                "boolean" => Expr::Bool(false),
                _ => {
                    return Err(err(
                        "途中の return には int / double / boolean の関数型を指定してください",
                    ));
                }
            };
            let mut simple = b.clone();
            if lower_returns(&mut simple, &slot).is_ok() {
                b = simple;
            } else {
                if !matches!(b.stmts.last(), Some(Stmt::Return(_))) {
                    return Err(err("すべての分岐を return で終了してください"));
                }
                let running = self.fresh();
                out.push(bind(running.clone(), Expr::Bool(true), None));
                guard_returns(&mut b, &slot, &running)?;
            }
            out.push(bind(slot.clone(), init, ty(&f.result)));
            self.inline_block(&mut b, &mut sub, out)?;
            self.asynchronous = prev;
            return Ok(var(&slot));
        }
        let ret = if matches!(b.stmts.last(), Some(Stmt::Return(_))) {
            b.stmts.pop()
        } else {
            None
        };
        self.inline_block(&mut b, &mut sub, out)?;
        if self.depth > 32 {
            return Err(err("関数の再帰展開はできません"));
        }
        self.depth += 1;
        let result = if let Some(Stmt::Return(v)) = ret {
            let v = self.expr(v, &mut sub, out, false)?;
            self.save(out, v, ty(&f.result))
        } else {
            if !f.result.is_empty() && f.result != "void" {
                return Err(err("関数の戻り値がありません"));
            }
            Expr::Int(0)
        };
        self.depth -= 1;
        self.asynchronous = prev;
        Ok(result)
    }
    fn expr(&mut self, e: Expr, env: &mut Env, out: &mut Vec<Stmt>, drive: bool) -> Result<Expr> {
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
                                callee: "#resume:boundary".into(),
                                args: vec![],
                            });
                        }
                    }
                    Ok(Expr::Call {
                        callee: "#resume:yield".into(),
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
    fn finish_parent(env: &mut Env, out: &mut Vec<Stmt>) {
        if let Some(p) = env.parent.take() {
            let mut pc = 0;
            checkpoints(&mut out[p.start + 1..], p.id, p.index, &mut pc);
            out[p.start] = marker("task", &[p.id, p.index, pc]);
            out.push(marker("done", &[p.id, p.index]));
            out.push(marker("join", &[p.id, p.index + 1]));
        }
    }
    fn wait(env: &mut Env, out: &mut Vec<Stmt>, name: &str) {
        if let Some(p) = &mut env.parent
            && let Some(i) = p.waits.remove(name)
        {
            out.push(marker("wait", &[i]));
        }
    }
    fn join(&mut self, env: &mut Env, out: &mut Vec<Stmt>) -> Result<()> {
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
    fn mapped(&mut self, group: &Expr, env: &mut Env, out: &mut Vec<Stmt>) -> Result<Option<Expr>> {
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
    fn dynamic_group(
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
            callee: "#resume:lane".into(),
            args: vec![Expr::Int(id as i64)],
        };
        let pool = receiver;
        let arg = if pool.is_some() {
            Expr::Call {
                callee: "#resume:input".into(),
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
        let live = super::liveness::Liveness::analyze(&body);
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
                "#resume:pool"
            } else {
                "#resume:dynamic"
            }
            .into(),
            args,
        }));
        out.push(marker("task", &[id, 0, pc]));
        out.append(&mut body.stmts);
        if let Some((site, _)) = pool {
            out.push(Stmt::Expr(Expr::Call {
                callee: "#resume:pool_done".into(),
                args: vec![Expr::Int(id as i64), var(&site.active)],
            }));
        } else {
            out.push(marker("complete", &[id, 0]));
        }
        out.push(marker("join", &[id, 0]));
        Ok(())
    }
    fn all(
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
    fn batch(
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
            callee: "#resume:load".into(),
            args: vec![buffer.clone(), i],
        };
        self.serial += 1;
        let id = self.serial;
        let lane = Expr::Call {
            callee: "#resume:index".into(),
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
        out.push(marker("batch", &[id, count, pc]));
        out.push(marker("task", &[id, 0, pc]));
        out.append(&mut body);
        out.push(Stmt::Expr(Expr::Call {
            callee: "#resume:store".into(),
            args: vec![buffer.clone(), lane, v],
        }));
        out.push(marker("done", &[id, 0]));
        out.push(marker("join", &[id, count]));
        Ok(names
            .into_iter()
            .enumerate()
            .map(|(i, name)| (name, self.save(out, element(Expr::Int(i as i64)), None)))
            .collect())
    }
    fn schedule(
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
                        || super::object::block_returns(&m.body).is_empty();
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
                if matches!(&v,Expr::Call{callee,..} if callee=="#resume:yield" || callee=="#event:16")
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
                    has_inner |= matches!(e,Expr::Call{callee,..} if callee=="#resume:nested")
                });
            }
            total += pc;
            scheduled.push((body, pc));
        }
        let scheduled_group =
            combine.is_some() || spawned || (total != 0 && (count > 1 || nested || has_inner));
        if scheduled_group {
            out.push(marker(
                "group",
                &[id, count + usize::from(spawned), usize::from(spawned)],
            ));
        }
        for (i, (mut body, pc)) in scheduled.into_iter().enumerate() {
            if scheduled_group {
                out.push(marker("task", &[id, i, pc]));
            } else {
                clear_checkpoints(&mut body);
            }
            out.append(&mut body);
            if scheduled_group {
                out.push(if spawned {
                    marker("notify", &[id, i, count])
                } else {
                    marker("done", &[id, i])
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
            out.push(marker("task", &[id, count, 0]));
        } else if scheduled_group {
            out.push(marker("join", &[id, count]));
        }
        self.group = nested;
        Ok(results)
    }
}
// Only splice bodies with a single terminal return. Non-local exits must
// retain their original method boundary and cleanup chain.
fn safe_inline(s: &Stmt) -> bool {
    match s {
        Stmt::If {
            then_branch,
            else_branch,
            ..
        } => std::iter::once(then_branch).chain(else_branch).all(|b| {
            b.stmts.iter().all(|s| {
                matches!(s, Stmt::Throw(_)) || (!matches!(s, Stmt::Return(_)) && safe_inline(s))
            })
        }),
        Stmt::For { body, .. } | Stmt::Block(body) => body
            .stmts
            .iter()
            .all(|s| !matches!(s, Stmt::Return(_)) && safe_inline(s)),
        Stmt::Match { .. } | Stmt::SetField { .. } | Stmt::WithScope { .. } | Stmt::Throw(_) => {
            false
        }
        _ => true,
    }
}
fn checkpoints(stmts: &mut [Stmt], id: usize, index: usize, pc: &mut usize) {
    for s in stmts {
        match s {
            // Link the inner queue to this continuation only once. A
            // grandparent must not take ownership of a child's checkpoints.
            Stmt::Expr(Expr::Call { callee, args }) if callee == "#resume:group" => {
                *pc += 1;
                *callee = "#resume:nested".into();
                args.extend([id, index, *pc].map(|i| Expr::Int(i as i64)));
            }
            Stmt::Expr(Expr::Call { callee, args })
                if callee == "#resume:wait" && args.len() == 1 =>
            {
                let Expr::Int(target) = args[0] else {
                    unreachable!()
                };
                *pc += 1;
                *s = marker("wait", &[id, index, *pc, target as usize]);
            }
            Stmt::Expr(Expr::Call { callee, .. }) if callee == "#resume:yield" => {
                *pc += 1;
                *s = marker("pause", &[id, index, *pc])
            }
            Stmt::Block(b) | Stmt::For { body: b, .. } => checkpoints(&mut b.stmts, id, index, pc),
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                checkpoints(&mut then_branch.stmts, id, index, pc);
                if let Some(b) = else_branch {
                    checkpoints(&mut b.stmts, id, index, pc)
                }
            }
            _ => {}
        }
    }
}
fn clear_checkpoints(stmts: &mut [Stmt]) {
    for s in stmts {
        match s {
            Stmt::Expr(Expr::Call { callee, .. }) if callee == "#resume:pause" => {
                *s = marker("yield", &[])
            }
            Stmt::Block(b) | Stmt::For { body: b, .. } => clear_checkpoints(&mut b.stmts),
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                clear_checkpoints(&mut then_branch.stmts);
                if let Some(b) = else_branch {
                    clear_checkpoints(&mut b.stmts)
                }
            }
            _ => {}
        }
    }
}

fn borrowed(job: &Expr, root: &str) -> bool {
    match job {
        Expr::MethodCall { args, .. } | Expr::Call { args, .. } => args
            .iter()
            .any(|e| matches!(e,Expr::Variable{name,..} if name==root)),
        _ => false,
    }
}

// Check the direct DI call graph while async declarations and Task.run are
// still visible. A synchronous helper cannot reenter an active executor.
fn validate_calls(di: &ResolvedDi) -> Result<()> {
    fn visit<'a>(
        di: &'a ResolvedDi,
        c: &'a ClassDecl,
        m: &'a MethodDecl,
        active: &mut HashSet<(&'a str, &'a str)>,
        done: &mut HashSet<(&'a str, &'a str)>,
    ) -> Result<()> {
        let key = (c.name.as_str(), m.name.as_str());
        if done.contains(&key) {
            return Ok(());
        }
        if !active.insert(key) {
            if m.is_async {
                return Err(err("非同期再帰には対応していません").located(c, m.span));
            }
            return Ok(());
        }
        let mut error = None;
        crate::visit::walk_stmts(&m.body.stmts, &mut |e| {
            if error.is_some() {
                return;
            }
            if matches!(task(e), Some(("run", _))) {
                error = Some(err("async 実行中は Task.run に再入できません").located(c, m.span));
                return;
            }
            let Expr::MethodCall {
                receiver, method, ..
            } = e
            else {
                return;
            };
            let target = match &**receiver {
                Expr::This => Some(c),
                Expr::Field { object, field } if matches!(**object, Expr::This) => c
                    .ctor_params
                    .iter()
                    .find(|p| p.name == *field)
                    .and_then(|p| di.classes.get(&p.type_name)),
                _ => None,
            };
            if let Some(t) = target
                && let Some(next) = t.methods.iter().find(|n| n.name == *method)
            {
                error = visit(di, t, next, active, done).err();
            }
        });
        active.remove(&key);
        done.insert(key);
        if let Some(e) = error {
            return Err(e);
        }
        Ok(())
    }
    let mut done = HashSet::new();
    for c in di.classes.values() {
        for m in c.methods.iter().filter(|m| m.is_async) {
            visit(di, c, m, &mut HashSet::new(), &mut done)?
        }
    }
    Ok(())
}

// Follow constructor injection by provider type. A job may reach the same
// provider more than once, so merge its accesses before comparing siblings.
fn provider_access(
    di: &ResolvedDi,
    c: &ClassDecl,
    stmts: &[Stmt],
    seen: &mut HashSet<(String, String)>,
    access: &mut HashMap<String, bool>,
) {
    fn writes(s: &Stmt) -> bool {
        match s {
            Stmt::SetField { .. } | Stmt::WithScope { .. } => true,
            Stmt::Block(b) | Stmt::For { body: b, .. } => b.stmts.iter().any(writes),
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => std::iter::once(then_branch)
                .chain(else_branch)
                .any(|b| b.stmts.iter().any(writes)),
            Stmt::Match { arms, .. } => arms.iter().any(|a| a.body.stmts.iter().any(writes)),
            _ => false,
        }
    }
    if stmts.iter().any(writes) {
        access.insert(c.name.clone(), true);
    }
    let injected = |name: &str| {
        c.ctor_params
            .iter()
            .find(|p| p.name == name)
            .map(|p| &p.type_name)
    };
    crate::visit::walk_stmts(stmts, &mut |e| {
        if let Expr::Field { object, field } = e
            && matches!(**object, Expr::This)
            && injected(field).is_none()
        {
            access.entry(c.name.clone()).or_insert(false);
        }
        let Expr::MethodCall {
            receiver, method, ..
        } = e
        else {
            return;
        };
        let target = match &**receiver {
            Expr::This => c,
            Expr::Field { object, field } if matches!(**object, Expr::This) => {
                let name = injected(field).unwrap_or(&c.name);
                let Some(t) = di.classes.get(name).filter(|_| injected(field).is_some()) else {
                    access.insert(name.clone(), true);
                    return;
                };
                t
            }
            _ => return,
        };
        if !seen.insert((target.name.clone(), method.clone())) {
            return;
        }
        if let Some(m) = target.methods.iter().find(|m| m.name == *method) {
            if let Some(layers) = di
                .decorator_artifacts
                .method_hooks
                .get(&(target.name.clone(), method.clone()))
            {
                for l in layers {
                    for e in l.before.iter().chain(&l.after).chain(&l.error) {
                        provider_access(di, target, &[Stmt::Expr(e.clone())], seen, access);
                    }
                }
            }
            provider_access(di, target, &m.body.stmts, seen, access);
        } else {
            access.insert(target.name.clone(), true);
        }
    });
}

fn uniform_prefix(pass: &Lower<'_>, jobs: &[(String, Expr)]) -> bool {
    let Expr::MethodCall {
        receiver, method, ..
    } = &jobs[0].1
    else {
        return false;
    };
    if !matches!(**receiver,Expr::This) || !pass.class.decorators.is_empty() ||
        !jobs.iter().all(|(_,e)|matches!(e,Expr::MethodCall{receiver,method:m,..} if matches!(**receiver,Expr::This)&&m==method)){return false;}
    let Some(m) = pass.method(&jobs[0].1) else {
        return false;
    };
    if !m.decorators.is_empty() || !m.is_async || template(&m) {
        return false;
    }
    fn empty_turn(s: &Stmt) -> bool {
        matches!(s,Stmt::Expr(e) if matches!(await_arg(e).and_then(task),Some(("yield",[]))))
    }
    fn empty_rounds(s: &Stmt) -> bool {
        if empty_turn(s) {
            return true;
        }
        let Stmt::For {
            init: Some(init),
            cond: Some(Expr::Binary { op, left, right }),
            step: Some(Expr::Assign { name, value }),
            body,
        } = s
        else {
            return false;
        };
        let same = |e: &Expr| matches!(e,Expr::Variable{name:n,..} if n==name);
        matches!(&**init,Stmt::Let{name:n,init:Some(Expr::Int(0)),type_ann:None} if n==name)
            && op == "<"
            && same(left)
            && matches!(**right, Expr::Int(_))
            && matches!(&**value,Expr::Binary{op,left,right} if op=="+" && same(left) && matches!(**right,Expr::Int(1)))
            && body.stmts.iter().all(empty_turn)
    }
    let prefix = m.body.stmts.iter().take_while(|s| empty_rounds(s)).count();
    let mut suspended = false;
    crate::visit::walk_stmts(&m.body.stmts[prefix..], &mut |e| {
        suspended |= await_arg(e).is_some() || task(e).is_some()
    });
    prefix > 0 && !suspended
}

fn block(stmts: Vec<Stmt>) -> Block {
    Block {
        spans: vec![Default::default(); stmts.len()],
        stmts,
    }
}
fn async_result(m: &MethodDecl) -> &str {
    m.return_type_name
        .as_deref()
        .and_then(|r| r.strip_prefix("Future<")?.strip_suffix('>'))
        .unwrap_or("")
}
fn terminal_only(b: &Block) -> bool {
    super::object::block_returns(b).len()
        <= usize::from(matches!(b.stmts.last(), Some(Stmt::Return(_))))
}
fn can_branch(m: &MethodDecl) -> bool {
    matches!(async_result(m), "int" | "boolean" | "double")
        && !terminal_only(&m.body)
        && (lower_returns(&mut m.body.clone(), "").is_ok()
            || (matches!(m.body.stmts.last(), Some(Stmt::Return(_)))
                && guard_returns(&mut m.body.clone(), "", "").is_ok()))
}
// Convert a returning if/else (including a guard followed by a tail)
// to an assignment on each path. Never let a child return from its parent.
fn lower_returns(b: &mut Block, slot: &str) -> Result<()> {
    let bad = || err("すべての分岐を return で終了してください");
    for i in 0..b.stmts.len() {
        let last = i + 1 == b.stmts.len();
        match &b.stmts[i] {
            Stmt::Return(_) if last => {
                let Some(Stmt::Return(value)) = b.stmts.pop() else {
                    unreachable!()
                };
                b.stmts.push(Stmt::Expr(Expr::Assign {
                    name: slot.into(),
                    value: Box::new(value),
                }));
                return Ok(());
            }
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } if !super::object::block_returns(then_branch).is_empty() => {
                if !last && else_branch.is_some() {
                    return Err(bad());
                }
                let tail = block(b.stmts.split_off(i + 1));
                b.spans.truncate(i + 1);
                let Stmt::If {
                    then_branch,
                    else_branch,
                    ..
                } = &mut b.stmts[i]
                else {
                    unreachable!()
                };
                lower_returns(then_branch, slot)?;
                lower_returns(else_branch.get_or_insert(tail), slot)?;
                return Ok(());
            }
            stmt if safe_inline(stmt) && !matches!(stmt, Stmt::Return(_)) => {}
            _ => return Err(bad()),
        }
    }
    Err(bad())
}

fn method_call(receiver: Expr, name: &str, args: Vec<Expr>) -> Expr {
    Expr::MethodCall {
        receiver: Box::new(receiver),
        method: name.into(),
        args,
        type_args: vec![],
        span: None,
    }
}

fn is_yield(s: &Stmt) -> bool {
    matches!(s,Stmt::Expr(e) if matches!(await_arg(e).and_then(task),Some(("yield",[]))))
}
// Retain the allocation-free phase traversal if no child carries local
// state into the next phase and all yields are unconditional.
fn needs_frames(b: &Block) -> bool {
    let mut prior = HashSet::new();
    for part in b.stmts.split(is_yield) {
        if part
            .iter()
            .any(|s| !matches!(s, Stmt::Expr(_) | Stmt::Let { .. } | Stmt::Return(_)))
        {
            return true;
        }
        let mut needs = false;
        crate::visit::walk_stmts(part, &mut |e| {
            needs |= await_arg(e).is_some()
                || task(e).is_some()
                || matches!(e,Expr::Assign{name,..}|Expr::Variable{name,..} if prior.contains(name));
        });
        if needs {
            return true;
        }
        for stmt in part {
            if let Stmt::Let { name, .. } = stmt {
                prior.insert(name.clone());
            }
        }
    }
    false
}
fn collect_slots(
    b: &Block,
    live: &super::liveness::Liveness,
    slots: &mut std::collections::BTreeSet<String>,
) {
    for s in &b.stmts {
        match s {
            Stmt::Expr(Expr::Call { callee, .. }) if callee == "#resume:pause" => {
                if let Some(names) = live.before(s) {
                    slots.extend(names.iter().filter(|n| n.starts_with("lane.")).cloned());
                }
            }
            Stmt::Block(b) | Stmt::For { body: b, .. } => collect_slots(b, live, slots),
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                collect_slots(then_branch, live, slots);
                if let Some(b) = else_branch {
                    collect_slots(b, live, slots);
                }
            }
            _ => {}
        }
    }
}

// A return inside a loop terminates only this child. Guard the remainder of
// the enclosing block, including the loop step and next condition.
fn guard_returns(b: &mut Block, slot: &str, running: &str) -> Result<bool> {
    fn guard(flag: &str, then_branch: Block) -> Stmt {
        Stmt::If {
            cond: var(flag),
            then_branch,
            else_branch: None,
        }
    }
    for i in 0..b.stmts.len() {
        let exits = match &mut b.stmts[i] {
            Stmt::Expr(Expr::Call { callee, .. })
                if slot.is_empty() && callee == "#stream.break" =>
            {
                b.stmts[i] = Stmt::Expr(Expr::Assign {
                    name: running.into(),
                    value: Box::new(Expr::Bool(false)),
                });
                true
            }
            Stmt::Return(_) if slot.is_empty() => false,

            Stmt::Return(value) => {
                let value = std::mem::replace(value, Expr::Null);
                b.stmts[i] = Stmt::Block(block(vec![
                    Stmt::Expr(Expr::Assign {
                        name: slot.into(),
                        value: Box::new(value),
                    }),
                    Stmt::Expr(Expr::Assign {
                        name: running.into(),
                        value: Box::new(Expr::Bool(false)),
                    }),
                ]));
                true
            }
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                let yes = guard_returns(then_branch, slot, running)?;
                let no = if let Some(other) = else_branch {
                    guard_returns(other, slot, running)?
                } else {
                    false
                };
                yes || no
            }
            Stmt::For {
                cond, step, body, ..
            } => {
                let exits = guard_returns(body, slot, running)?;
                if exits {
                    *cond = Some(Expr::Ternary {
                        cond: Box::new(var(running)),
                        then_expr: Box::new(Expr::Ternary {
                            cond: Box::new(cond.take().unwrap_or(Expr::Bool(true))),
                            then_expr: Box::new(Expr::Bool(true)),
                            else_expr: Box::new(Expr::Bool(false)),
                        }),
                        else_expr: Box::new(Expr::Bool(false)),
                    });
                    if let Some(step) = step.take() {
                        body.stmts
                            .push(guard(running, block(vec![Stmt::Expr(step)])));
                        body.spans.push(Default::default());
                    }
                }
                exits
            }
            Stmt::Block(body) => guard_returns(body, slot, running)?,
            Stmt::Match { .. } | Stmt::WithScope { .. } | Stmt::SetField { .. } => {
                return Err(err("この制御構造では途中の return を展開できません"));
            }
            _ => false,
        };
        if exits {
            if i + 1 < b.stmts.len() {
                let mut tail = block(b.stmts.split_off(i + 1));
                b.spans.truncate(i + 1);
                guard_returns(&mut tail, slot, running)?;
                b.stmts.push(guard(running, tail));
                b.spans.push(Default::default());
            }
            return Ok(true);
        }
    }
    Ok(false)
}
