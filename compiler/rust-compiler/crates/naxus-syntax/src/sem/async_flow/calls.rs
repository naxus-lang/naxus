use super::*;

impl Lower<'_> {
    pub(super) fn unpack(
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
    pub(super) fn require_async(&self) -> Result<()> {
        if self.asynchronous {
            Ok(())
        } else {
            Err(err(
                "await は async メソッドまたは async アロー関数内で使用してください",
            ))
        }
    }
    pub(super) fn future(&self, e: &Expr, env: &Env) -> bool {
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
    pub(super) fn prepare(
        &mut self,
        mut job: Expr,
        env: &mut Env,
        out: &mut Vec<Stmt>,
    ) -> Result<Expr> {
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
    pub(super) fn arguments(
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
    pub(super) fn inline_block(
        &mut self,
        b: &mut Block,
        env: &mut Env,
        out: &mut Vec<Stmt>,
    ) -> Result<()> {
        if self.depth > 32 || self.serial > 50000 {
            return Err(err("関数の再帰展開はできません"));
        }
        if !crate::sem::object::block_returns(b).is_empty() {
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
    pub(super) fn invoke(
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
}
