use super::*;

impl Lower<'_> {
    pub(super) fn pipeline(
        &mut self,
        e: &Expr,
        env: &Env,
        out: &mut Vec<Stmt>,
    ) -> Result<Option<Pipeline>> {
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
}
