use super::*;

// Registration input only. Negative event results still signal failure.
const NO_DEADLINE: i64 = -1;

pub(super) fn controller() -> Expr {
    event(7, vec![Expr::Int(0), Expr::Int(NO_DEADLINE)])
}

pub(super) fn stateless(m: &MethodDecl) -> bool {
    let mut stateful = false;
    crate::visit::walk_stmts(&m.body.stmts, &mut |e| stateful |= matches!(e, Expr::This));
    !stateful
        && !m
            .body
            .stmts
            .iter()
            .any(|s| matches!(s, Stmt::SetField { .. }))
}
pub(super) enum Combine {
    Settled,
    Race(Expr),
}
pub(super) fn event(op: i32, args: Vec<Expr>) -> Expr {
    Expr::Call {
        callee: format!("#event:{op}"),
        args,
    }
}
pub(super) fn signal_id(e: &Expr, env: &Env) -> Option<Expr> {
    match e {
        Expr::Variable { name, .. } => env.signals.get(name).cloned(),
        Expr::Field { object, field } if field == "signal" => {
            if let Expr::Variable { name, .. } = &**object
                && let Some(id) = env.signals.get(&format!("{name}.signal"))
            {
                return Some(id.clone());
            }
            signal_id(object, env)
        }
        _ => None,
    }
}
impl Lower<'_> {
    pub(super) fn generator(&self, e: &Expr) -> Option<MethodDecl> {
        self.method(e).filter(|m| {
            m.return_type_name
                .as_deref()
                .is_some_and(|t| t.starts_with("AsyncStream<"))
        })
    }
    pub(super) fn submit(
        &mut self,
        op: i32,
        x: Expr,
        signal: Expr,
        strings: Vec<Expr>,
        out: &mut Vec<Stmt>,
    ) -> Expr {
        let mut args = vec![
            x,
            self.limit.clone().unwrap_or(Expr::Int(NO_DEADLINE)),
            signal,
        ];
        args.extend(strings);
        let id = self.save(out, event(op, args), None);
        out.push(Stmt::For {
            init: None,
            cond: Some(event(11, vec![id.clone()])),
            step: None,
            body: block(vec![resume::yield_now()]),
        });
        out.push(Stmt::Expr(event(12, vec![id.clone()])));
        id
    }
    pub(super) fn event_expr(
        &mut self,
        e: &Expr,
        env: &mut Env,
        out: &mut Vec<Stmt>,
        drive: bool,
    ) -> Result<Option<Expr>> {
        if let Expr::Field { object, field } = e
            && let Expr::Variable { name, .. } = &**object
            && let Some((value, code, narrow)) = env.settled.get(name)
        {
            return Ok(Some(match (field.as_str(), narrow) {
                ("ok", _) => Expr::Binary {
                    op: "==".into(),
                    left: Box::new(code.clone()),
                    right: Box::new(Expr::Int(0)),
                },
                ("value", Some(true)) => value.clone(),
                ("error", Some(false)) => code.clone(),
                _ => return Err(err("if (result.ok) で成功と失敗を判別してください")),
            }));
        }
        if let Some(("race", [group])) = task(e)
            && drive
        {
            let Expr::ArrayLit { elements } = group else {
                return Err(err("race には配列を指定してください"));
            };
            if elements.is_empty() {
                return Err(err("race の子が必要です"));
            }
            let flag = self.save(out, Expr::Int(0), None);
            self.combine = Some(Combine::Race(flag.clone()));
            let parts = self.all(group.clone(), env, out)?;
            let mut args = vec![flag];
            args.extend(parts.into_iter().map(|(_, v)| v));
            return Ok(Some(Expr::Call {
                callee: "#guard:pick".into(),
                args,
            }));
        }
        if let Expr::Field { object, field } = e
            && field == "aborted"
            && let Some(id) = signal_id(object, env)
        {
            return Ok(Some(event(10, vec![id])));
        }
        if let Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        } = e
        {
            if method == "timeout"
                && drive
                && args.len() == 1
                && (self.future(receiver, env)
                    || matches!(&**receiver,Expr::Variable{name,..} if env.pending.iter().any(|p|p.0==*name && !p.2)))
            {
                let time = self.expr(args[0].clone(), env, out, false)?;
                let timer = self.save(out, event(8, vec![time]), None);
                let prev = self.limit.replace(timer);
                let group = std::mem::replace(&mut self.group, true);
                let value = self.expr(*receiver.clone(), env, out, true)?;
                self.group = group;
                self.limit = prev;
                return Ok(Some(value));
            }
            if args.is_empty()
                && let Some(id) = signal_id(receiver, env)
            {
                let key = match &**receiver {
                    Expr::Variable { name, .. } => Some(name),
                    _ => None,
                };
                return Ok(Some(event(
                    match method.as_str() {
                        "cancel" if key.is_some_and(|n| env.cancellable.contains(n)) => 9,
                        "abort" if key.is_some_and(|n| env.controllers.contains(n)) => 9,
                        "throwIfAborted" => 17,
                        _ => return Err(err("読み取り専用の AbortSignal または不正な操作です")),
                    },
                    vec![id],
                )));
            }
        }
        let Some((name, args)) = task(e) else {
            return Ok(None);
        };
        if matches!(name, "socketPort" | "closeSocket") {
            let [handle] = args else {
                return Err(err("ソケットを指定してください"));
            };
            let h = self.expr(handle.clone(), env, out, false)?;
            return Ok(Some(event(
                if name == "socketPort" { 31 } else { 30 },
                vec![h],
            )));
        }
        let (op, n) = match name {
            "sleep" => (1, 1),
            "readTextAsync" => (2, 1),
            "writeTextAsync" => (3, 2),
            "readSocketAsync" => (5, 1),
            "writeSocketAsync" => (6, 2),
            "listenAsync" => (22, 2),
            "connectAsync" => (23, 2),
            "acceptAsync" => (24, 1),
            "connectTlsAsync" => (25, 2),
            "readBytesAsync" => (26, 1),
            "writeBytesAsync" => (27, 2),
            "acceptTlsAsync" => (32, 3),
            _ => return Ok(None),
        };
        if !drive || !(n..=n + 1).contains(&args.len()) {
            return Err(err("非同期操作の引数と await を確認してください"));
        }
        if env.pending.iter().any(|p| p.2) {
            self.join(env, out)?;
        }
        let signal = if args.len() > n {
            signal_id(&args[n], env).ok_or_else(|| err("AbortSignal が必要です"))?
        } else {
            self.signal.clone().unwrap_or(Expr::Int(0))
        };
        let mut values = vec![];
        for v in &args[..n] {
            values.push(self.expr(v.clone(), env, out, false)?);
        }
        let x = if matches!(op, 22 | 23 | 25) {
            values.remove(1)
        } else if matches!(op, 1 | 5 | 6 | 24 | 26 | 27 | 32) {
            values.remove(0)
        } else {
            Expr::Int(0)
        };
        let id = self.submit(op, x, signal, values, out);
        if matches!(op, 22..=25 | 32) {
            return Ok(Some(self.save(out, event(28, vec![id]), None)));
        }
        if op == 26 {
            return Ok(Some(self.save(out, event(29, vec![id]), None)));
        }
        let close = event(16, vec![id.clone()]);
        if op == 2 || op == 5 {
            let value = self.save(out, event(15, vec![id]), None);
            out.push(Stmt::Expr(close));
            Ok(Some(value))
        } else {
            Ok(Some(close))
        }
    }
}

impl Lower<'_> {
    pub(super) fn enumerate(
        &mut self,
        name: &str,
        source: &Expr,
        body: &Block,
        env: &mut Env,
        out: &mut Vec<Stmt>,
        stream: bool,
    ) -> Result<()> {
        if !stream {
            let Expr::Variable { name: key, .. } = source else {
                return Err(err("関数配列を指定してください"));
            };
            if let Some(list) = env.lists.get(key) {
                return self.dispatch(list, name, body, env, out);
            }
            let handlers = env
                .handlers
                .get(key)
                .ok_or_else(|| err("関数配列が必要です"))?;
            for handler in handlers {
                let mut sub = env.clone();
                sub.functions.insert(name.into(), handler.clone());
                let mut b = body.clone();
                self.block(&mut b, &mut sub)?;
                out.push(Stmt::Block(b));
            }
            return Ok(());
        }
        self.require_async()?;
        let source = if let Expr::Variable { name: key, .. } = source {
            env.streams
                .remove(key)
                .ok_or_else(|| err("AsyncStream は一度だけ列挙してください"))?
        } else {
            source.clone()
        };
        if let Some(m) = self.generator(&source)
            && let Expr::MethodCall { receiver, args, .. } = &source
        {
            if !matches!(**receiver, Expr::This) {
                if !stateless(&m) {
                    return Err(err(
                        "状態を持つ Provider の列挙には同じクラス内のジェネレータを使用してください",
                    ));
                }
            }
            if self.depth >= 24
                || !m.decorators.is_empty()
                || !super::super::object::block_returns(&m.body).is_empty()
            {
                return Err(err(
                    "ジェネレータの再帰・return・フックには対応していません",
                ));
            }
            let mut sub = self.arguments(&m.params, args.clone(), env, out)?;
            for (k, v) in &env.renames {
                sub.renames.entry(k.clone()).or_insert_with(|| v.clone());
            }
            let result = m.return_type_name.unwrap();
            sub.consumer = Some((
                name.into(),
                result[12..result.len() - 1].into(),
                body.clone(),
                env.reactive.clone(),
            ));
            let mut b = m.body;
            self.depth += 1;
            let old = std::mem::replace(&mut self.inline, true);
            self.block(&mut b, &mut sub)?;
            self.inline = old;
            self.depth -= 1;
            out.push(Stmt::Block(b));
            return Ok(());
        }
        let Some(("readLinesAsync", [path])) = task(&source) else {
            return Err(err("AsyncStream<T> が必要です"));
        };
        let path = self.expr(path.clone(), env, out, false)?;
        let path = self.save(out, path, None);
        let cursor = self.fresh();
        out.push(bind(cursor.clone(), Expr::Int(0), None));
        let more = self.fresh();
        out.push(bind(more.clone(), Expr::Bool(true), None));
        let mut loop_body = vec![];
        let id = self.submit(4, var(&cursor), Expr::Int(0), vec![path], &mut loop_body);
        loop_body.push(Stmt::Expr(Expr::Assign {
            name: cursor.clone(),
            value: Box::new(event(13, vec![id.clone()])),
        }));
        let mut sub = env.clone();
        let slot = self.fresh();
        sub.renames.insert(name.into(), slot.clone());
        let mut consume = body.clone();
        self.block(&mut consume, &mut sub)?;
        let close = Stmt::Expr(event(16, vec![id.clone()]));
        loop_body.push(Stmt::If {
            cond: event(14, vec![id.clone()]),
            then_branch: block(vec![Stmt::Expr(Expr::Assign {
                name: more.clone(),
                value: Box::new(Expr::Bool(false)),
            })]),
            else_branch: Some(block(vec![
                bind(slot, event(15, vec![id]), None),
                close,
                Stmt::Block(consume),
            ])),
        });
        out.push(Stmt::For {
            init: None,
            cond: Some(var(&more)),
            step: None,
            body: block(loop_body),
        });
        out.push(Stmt::Expr(event(19, vec![var(&cursor)])));
        Ok(())
    }
}
