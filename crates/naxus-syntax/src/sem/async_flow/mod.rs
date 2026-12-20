//! Specialize lexical closures and bounded async groups before ownership checking.
//! Internal names contain dots, which cannot occur in source identifiers.

mod buffer;
mod calls;
mod events;
mod expression;
mod frames;
mod groups;
mod handlers;
mod inline;
mod provider;
mod reactive;
pub mod resume;
use resume::Resume;
mod schedule;
mod statement;
mod validation;

use frames::{collect_slots, guard_returns, lower_returns, needs_frames, uniform_prefix};
use inline::{borrowed, checkpoints, clear_checkpoints, safe_inline};
use validation::{provider_access, validate_calls};

use crate::{Diagnostic, ast::*, di::ResolvedDi};
use std::collections::{HashMap, HashSet};
type Result<T> = std::result::Result<T, Diagnostic>;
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
