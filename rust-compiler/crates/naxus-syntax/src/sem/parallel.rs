//! Structured concurrency. Lower checked, non-escaping callbacks to a typed
//! plan before normal ownership checking. Captures remain operands of calls.
use super::types::{MethodTypes, infer_expr};
use crate::{Diagnostic, Numeric, ValType as V, ast::*, di::ResolvedDi};
use std::collections::{BTreeSet, HashMap, HashSet};
type Result<T> = std::result::Result<T, Diagnostic>;
fn err(s: impl AsRef<str>) -> Diagnostic {
    Diagnostic::new(s.as_ref())
}
#[derive(Debug, Clone)]
pub struct Callback {
    pub body: Block,
    pub captures: Vec<(String, V)>,
    pub binding: Option<(String, V)>,
    pub result: V,
}
#[derive(Debug, Clone)]
pub enum Kind {
    Atomic(String, String, String, V), // instruction, success, failure, value type
    Init(String),
    Finish,
    Spawn(Callback),
    Join(Option<String>),
    Lock(Callback),
    Send,
    Receive,
    Close,
    Batch {
        method: String,
        callbacks: Vec<Callback>,
        source: Option<V>,
    },
}
#[derive(Debug, Clone)]
pub struct Operation {
    pub kind: Kind,
    pub result: V,
}
pub fn id(name: &str) -> usize {
    name["#parallel:".len()..]
        .parse()
        .expect("internal operation")
}
fn opaque(name: &str) -> V {
    V::ClassInstance(format!("#thread:{name}"))
}
fn var(name: &str) -> Expr {
    Expr::Variable {
        name: name.into(),
        span: None,
    }
}
fn name(e: &Expr) -> Result<String> {
    if let Expr::Variable { name, .. } = e {
        Ok(name.clone())
    } else {
        Err(err("ローカル変数を指定してください"))
    }
}
fn scalar(t: &V) -> bool {
    matches!(t, V::Int | V::Double | V::Number(_) | V::Bool)
}
fn numeric(n: &str) -> Option<V> {
    match n {
        "boolean" | "bool" => Some(V::Bool),
        _ => Numeric::named(n).map(|n| n.ty()),
    }
}
fn safe_struct(di: &ResolvedDi, n: &str) -> bool {
    di.structs.get(n).is_some_and(|s| {
        !s.is_enum()
            && s.fields
                .iter()
                .all(|f| !f.nullable && numeric(&f.type_name).is_some())
    })
}
fn list() -> V {
    V::ListInstance {
        element_type: "int".into(),
        anon_element: None,
    }
}
#[derive(Clone)]
enum Special {
    Atomic(V),
    Mutex(V),
    Channel,
    Pool,
    Scope,
    Job,
}
#[derive(Clone)]
struct Job {
    handle: String,
    reads: BTreeSet<String>,
    exclusive: Option<String>,
    owned: Option<String>,
    result: V,
}
struct Pass<'a> {
    di: &'a mut ResolvedDi,
    class: &'a ClassDecl,
    params: HashMap<String, V>,
    locals: HashMap<String, V>,
    special: HashMap<String, Special>,
    owners: HashSet<String>,
    moved: HashSet<String>,
    jobs: Vec<Job>,
    scope: Option<String>,
    outer: HashSet<String>,
    worker: bool,
    locked: bool,
    writable: HashSet<String>,
    captures: BTreeSet<String>,
    depth: usize,
    pool: Option<String>,
}
pub fn lower(di: &mut ResolvedDi) -> Result<()> {
    let mut work = Vec::new();
    for (n, c) in &di.classes {
        for (i, m) in c.methods.iter().enumerate() {
            let mut needed = false;
            crate::visit::walk_stmts(&m.body.stmts, &mut |e| {
                needed |= matches!(e, Expr::Arrow { .. })
                    || matches!(e,Expr::Call{callee,..} if callee.starts_with("#new:"))
            });
            if needed {
                work.push((n.clone(), i));
            }
        }
    }
    work.sort();
    for (n, i) in work {
        let c = di.classes[&n].clone();
        let m = &c.methods[i];
        if !m.type_params.is_empty() || c.kind != DeclKind::Class {
            return Err(
                err("並行処理は具体的な class メソッドで使用してください").located(&c, m.span)
            );
        }
        let params = crate::method_param_types(di, m)?;
        let mut b = m.body.clone();
        let mut pass = Pass {
            di,
            class: &c,
            params,
            locals: HashMap::new(),
            special: HashMap::new(),
            owners: HashSet::new(),
            moved: HashSet::new(),
            jobs: vec![],
            scope: None,
            outer: HashSet::new(),
            worker: false,
            locked: false,
            writable: HashSet::new(),
            captures: BTreeSet::new(),
            depth: 0,
            pool: None,
        };
        pass.block(&mut b).map_err(|d| d.located(&c, m.span))?;
        if let Some(pool) = pass.pool.clone() {
            let e = pass.op(
                Kind::Init("pool".into()),
                opaque("pool"),
                vec![Expr::Int(0)],
            );
            b.stmts.insert(
                0,
                Stmt::Let {
                    name: pool,
                    type_ann: None,
                    init: Some(e),
                },
            );
            if let Some(s) = m.span {
                b.spans.insert(0, s);
            }
        }
        pass.di.classes.get_mut(&n).unwrap().methods[i].body = b;
    }
    Ok(())
}
impl Pass<'_> {
    fn op(&mut self, kind: Kind, result: V, args: Vec<Expr>) -> Expr {
        let i = self.di.parallel.len();
        if !matches!(kind, Kind::Atomic(..)) {
            self.di.decorator_artifacts.allocation_errors = true;
        }
        self.di.parallel.push(Operation { kind, result });
        Expr::Call {
            callee: format!("#parallel:{i}"),
            args,
        }
    }
    fn ty(&mut self, e: &Expr) -> Result<V> {
        let mut extra = HashMap::new();
        let mut ctx = MethodTypes {
            uses: None,
            calls: None,
            extents: &Default::default(),
            class: self.class,
            di: self.di,
            extra_structs: &mut extra,
            params: self.params.clone(),
            locals: self.locals.clone(),
        };
        let t = infer_expr(&mut ctx, e, "並行処理")?;
        if extra.contains_key("BoundsError") {
            self.di
                .decorator_artifacts
                .errors
                .insert("BoundsError".into());
        }
        self.di.structs.extend(extra);
        Ok(t)
    }
    fn lookup(&self, n: &str) -> Result<V> {
        self.locals
            .get(n)
            .or_else(|| self.params.get(n))
            .cloned()
            .ok_or_else(|| err(format!("未定義の変数 {n}")))
    }
    fn access(&mut self, n: &str, write: bool) -> Result<()> {
        if self.moved.contains(n) {
            return Err(err(format!("{n} の所有権は移動済みです")));
        }
        if self
            .jobs
            .iter()
            .any(|j| j.exclusive.as_deref() == Some(n) || (write && j.reads.contains(n)))
        {
            return Err(err(format!(
                "{n} は子スレッドが借用中です。先に join してください"
            )));
        }
        if self.worker && self.outer.contains(n) {
            if write {
                return Err(err(format!(
                    "キャプチャした {n} は変更できません。spawnMut または Atomic を使ってください"
                )));
            }
            let t = self.lookup(n)?;
            if !(scalar(&t)
                || matches!(t, V::Array { .. } | V::String)
                || matches!(&t,V::Struct(s) if safe_struct(self.di,s))
                || t == list()
                || matches!(
                    self.special.get(n),
                    Some(Special::Atomic(_) | Special::Mutex(_) | Special::Channel)
                ))
            {
                return Err(err(format!("{n} をスレッド間で共有できません")));
            }
            self.captures.insert(n.into());
        }
        Ok(())
    }
    fn atomic(&mut self, n: &str, t: V, method: &str, args: &mut Vec<Expr>) -> Result<Expr> {
        let (instr, count) = match method {
            "load" => ("load", 0),
            "store" => ("store", 1),
            "exchange" => ("xchg", 1),
            "compareExchange" => ("cmpxchg", 2),
            "fetchAdd" if t != V::Bool => ("add", 1),
            "fetchSub" if t != V::Bool => ("sub", 1),
            "fetchAnd" => ("and", 1),
            "fetchOr" => ("or", 1),
            "fetchXor" => ("xor", 1),
            _ => return Err(err("Atomic の操作または型が不正です")),
        };
        if args.len() < count || args.len() > count + if count == 2 { 2 } else { 1 } {
            return Err(err("Atomic の引数個数が不正です"));
        }
        let orders = args.split_off(count);
        let order = |e: &Expr| -> Result<&'static str> {
            if let Expr::Field { object, field } = e
                && name(object)? == "MemoryOrder"
            {
                match field.as_str() {
                    "Relaxed" => return Ok("monotonic"),
                    "Acquire" => return Ok("acquire"),
                    "Release" => return Ok("release"),
                    "AcqRel" => return Ok("acq_rel"),
                    "SeqCst" => return Ok("seq_cst"),
                    _ => {}
                }
            }
            Err(err("MemoryOrder の定数を指定してください"))
        };
        let success = orders.first().map(order).transpose()?.unwrap_or("seq_cst");
        let default = match success {
            "release" => "monotonic",
            "acq_rel" => "acquire",
            s => s,
        };
        let failure = orders.get(1).map(order).transpose()?.unwrap_or(default);
        if matches!(
            (instr, success),
            ("load", "release" | "acq_rel") | ("store", "acquire" | "acq_rel")
        ) || (count == 2
            && !(failure == "monotonic"
                || failure == default
                || (failure == "acquire" && default == "seq_cst")))
        {
            return Err(err("Atomic のメモリ順序が不正です"));
        }
        let mut values = vec![var(n)];
        for a in args {
            self.expr(a, None)?;
            if self.ty(a)? != t {
                return Err(err("Atomic の値の型が一致しません"));
            }
            values.push(a.clone());
        }
        Ok(self.op(
            Kind::Atomic(instr.into(), success.into(), failure.into(), t.clone()),
            if instr == "store" { V::Void } else { t },
            values,
        ))
    }
    fn init(&mut self, n: &str, callee: &str, args: &mut [Expr]) -> Result<Expr> {
        if self.worker || self.scope.is_some() || self.depth != 0 {
            return Err(err("同期型は Thread.scope の外で初期化してください"));
        }
        let (kind, ty) = callee[5..].split_once(':').unwrap();
        let [a] = args else {
            return Err(err("初期値を 1 個指定してください"));
        };
        self.expr(a, None)?;
        if matches!(a,Expr::Int(n) if *n<=0 || (kind=="ThreadPool" && *n>64))
            && matches!(kind, "ThreadPool" | "Channel")
        {
            return Err(err(
                "Channel の容量は正数、ThreadPool の人数は 1〜64 が必要です",
            ));
        }
        let t = self.ty(a)?;
        let (special, tag) = match kind {
            "Atomic"
                if numeric(ty) == Some(t.clone())
                    && matches!(
                        ty,
                        "bool" | "boolean" | "int" | "i64" | "i32" | "u32" | "u64"
                    ) =>
            {
                self.special.insert(n.into(), Special::Atomic(t.clone()));
                return Ok(self.op(
                    Kind::Atomic("new".into(), String::new(), String::new(), t),
                    opaque("atomic"),
                    vec![a.clone()],
                ));
            }
            "Mutex"
                if numeric(ty) == Some(t.clone())
                    || (t == V::Struct(ty.into()) && safe_struct(self.di, ty)) =>
            {
                if matches!(t, V::Struct(_)) {
                    if let Expr::Variable { name, .. } = a {
                        if !self.owners.contains(name) {
                            return Err(err("Mutex には所有する値が必要です"));
                        }
                        self.moved.insert(name.clone());
                    } else if !matches!(a, Expr::New { region: None, .. }) {
                        return Err(err("Mutex に借用値は保存できません"));
                    }
                }
                (Special::Mutex(t), "mutex")
            }
            "Channel" if ty == "int" && t == V::Int => (Special::Channel, "channel"),
            "ThreadPool" if ty.is_empty() && t == V::Int => (Special::Pool, "pool"),
            _ => return Err(err(format!("{kind}<{ty}> の初期値または型が不正です"))),
        };
        self.special.insert(n.into(), special);
        Ok(self.op(Kind::Init(tag.into()), opaque(tag), vec![a.clone()]))
    }
    fn callback(
        &mut self,
        arrow: &Expr,
        input: Option<V>,
        mutable: bool,
        locked: bool,
    ) -> Result<Callback> {
        let Expr::Arrow {
            params,
            body,
            is_async: false,
        } = arrow
        else {
            return Err(err("アロー関数が必要です"));
        };
        if params.len() > 1 || params.iter().any(|p| !p.type_name.is_empty()) {
            return Err(err("並行処理の引数は型注釈なしで最大 1 個です"));
        }
        let binding = &params.first().map(|p| p.name.clone());

        if binding.is_some() != input.is_some() {
            return Err(err("コールバックの引数個数が不正です"));
        }
        let mut b = body.as_ref().clone();
        let mut child = Pass {
            di: self.di,
            class: self.class,
            params: self.params.clone(),
            locals: self.locals.clone(),
            special: self.special.clone(),
            owners: HashSet::new(),
            moved: self.moved.clone(),
            jobs: self.jobs.clone(),
            scope: None,
            outer: self
                .params
                .keys()
                .chain(self.locals.keys())
                .cloned()
                .collect(),
            worker: true,
            locked,
            writable: HashSet::new(),
            captures: BTreeSet::new(),
            depth: 0,
            pool: None,
        };
        let binding = binding.clone().zip(input.map(|t| {
            if mutable && matches!(t, V::Struct(_)) {
                V::MutRef(Box::new(t))
            } else {
                t
            }
        }));
        if let Some((n, t)) = &binding {
            if child.outer.contains(n) || n == "this" {
                return Err(err("コールバック引数が外側の名前と重複しています"));
            }
            child.locals.insert(n.clone(), t.clone());
            if mutable {
                child.writable.insert(n.clone());
            }
        }
        let mut result = V::Void;
        let size = b.stmts.len();
        for (i, s) in b.stmts.iter_mut().enumerate() {
            if let Stmt::Return(e) = s {
                if i + 1 != size {
                    return Err(err("子の return は末尾に置いてください"));
                }
                child.expr(e, None)?;
                result = child.ty(e)?;
                if !(scalar(&result)
                    || result == V::Void
                    || matches!((&binding,e), (Some((n,t)),Expr::Variable{name,..}) if n==name&&t==&list()))
                {
                    return Err(err("子から参照や借用値を持ち出せません"));
                }
            } else {
                child.stmt(s)?;
            }
        }
        let mut captures = vec![];
        for n in &child.captures {
            captures.push((n.clone(), child.lookup(n)?));
        }
        drop(child);
        for (n, ty) in &captures {
            // A field or element projection could alias another capture or a
            // collection undergoing disjoint mutation. Require a known root.
            if !self.worker
                && matches!(ty, V::Array { .. } | V::ListInstance { .. } | V::Struct(_))
                && !self.owners.contains(n)
                && !self.params.contains_key(n)
            {
                return Err(err(format!("{n} の借用元を確認できません")));
            }
            self.access(n, false)?;
        }
        Ok(Callback {
            body: b,
            captures,
            binding,
            result,
        })
    }
    fn spawn(&mut self, scope: &str, method: &str, args: &[Expr], handle: &str) -> Result<Expr> {
        if self.worker || self.scope.as_deref() != Some(scope) || self.depth != 0 {
            return Err(err("spawn は Thread.scope の直下に置いてください"));
        }
        let mut operands = vec![var(scope)];
        let (source, input, arrow) = match (method, args) {
            ("spawn", [a]) => (None, None, a),
            ("spawnOwned" | "spawnMut", [v, a]) => {
                let n = name(v)?;
                self.access(&n, true)?;
                let t = self.lookup(&n)?;
                if !self.owners.contains(&n)
                    || !self.outer.contains(&n)
                    || !(t == list()
                        || matches!(&t,V::Struct(s) if safe_struct(self.di,s))
                        || scalar(&t)
                        || matches!(t, V::Array { .. }))
                {
                    return Err(err("スコープ外の独立した所有値が必要です"));
                }
                operands.push(v.clone());
                (Some(n), Some(t), a)
            }
            _ => return Err(err("spawn の引数が不正です")),
        };
        let cb = self.callback(arrow, input, source.is_some(), false)?;
        if cb.result == list() && method != "spawnOwned" {
            return Err(err("所有値の返却には spawnOwned が必要です"));
        }
        let mut reads = BTreeSet::new();
        for (n, t) in &cb.captures {
            if source.as_ref() == Some(n) || (!self.outer.contains(n) && !scalar(t)) {
                return Err(err(format!("{n} の借用期間が不正です")));
            }
            if !scalar(t) && !self.special.contains_key(n) {
                reads.insert(n.clone());
            }
            operands.push(var(n));
        }
        let owned = if method == "spawnOwned" {
            self.moved.insert(source.clone().unwrap());
            source.clone()
        } else {
            None
        };
        self.jobs.push(Job {
            handle: handle.into(),
            reads,
            exclusive: source,
            owned,
            result: cb.result.clone(),
        });
        self.special.insert(handle.into(), Special::Job);
        Ok(self.op(Kind::Spawn(cb), opaque("job"), operands))
    }
    fn batch(&mut self, n: &str, method: &str, args: &[Expr]) -> Result<Expr> {
        if self.worker {
            return Err(err("並列処理のネストはできません"));
        }
        let explicit = matches!(self.special.get(n), Some(Special::Pool));
        let pool = if explicit {
            n.into()
        } else {
            self.pool
                .get_or_insert_with(|| "#default.pool".to_string())
                .clone()
        };
        let mut ops = vec![var(&pool)];
        let mut callbacks = vec![];
        let mut source = None;
        let result;
        let kind = method
            .strip_prefix("parallel")
            .unwrap_or(method)
            .to_ascii_lowercase();
        if kind == "invoke" && (n == "Parallel" || explicit) {
            if args.is_empty() {
                return Err(err("invoke は 1 個以上の関数が必要です"));
            }
            for a in args {
                callbacks.push(self.callback(a, None, false, false)?)
            }
            result = V::Void;
        } else {
            let (src, a) = match args {
                [e, a] if explicit || n == "Parallel" => (name(e)?, a),
                [a] if method.starts_with("parallel") => (n.to_string(), a),
                _ => return Err(err("並列コレクションの引数が不正です")),
            };
            self.access(&src, true)?;
            let t = self.lookup(&src)?;
            let element = match &t {
                V::Array { element, .. } if element.ty() == V::Int => V::Int,
                V::ListInstance { element_type, .. } if element_type == "int" => V::Int,
                V::ListInstance { element_type, .. } if safe_struct(self.di, element_type) => {
                    V::Struct(element_type.clone())
                }
                _ => {
                    return Err(err(
                        "並列操作には int 配列、List<int> または数値 struct の List が必要です",
                    ));
                }
            };
            let modify = kind == "foreach";
            if modify && !self.owners.contains(&src) {
                return Err(err(
                    "parallelForEach は所有するコレクションを指定してください",
                ));
            }
            let cb = self.callback(a, Some(element.clone()), modify, false)?;
            if cb.captures.iter().any(|(v, _)| *v == src) {
                return Err(err("処理中のコレクションを再度キャプチャできません"));
            }
            result = match (kind.as_str(), &cb.result) {
                ("foreach", _) => V::Void,
                ("map", V::Int) => list(),
                ("sum", V::Int) | ("count", V::Bool) => V::Int,
                ("filter", V::Bool) if element == V::Int => list(),
                _ => return Err(err("並列操作の戻り型が不正です")),
            };
            callbacks.push(cb);
            source = Some(t);
            ops.push(var(&src));
        }
        for cb in &callbacks {
            if cb
                .captures
                .iter()
                .any(|(n, _)| matches!(self.special.get(n), Some(Special::Channel)))
            {
                return Err(err("ワーカープール内の Channel 待機は禁止です"));
            }
            ops.extend(cb.captures.iter().map(|(n, _)| var(n)))
        }
        Ok(self.op(
            Kind::Batch {
                method: kind,
                callbacks,
                source,
            },
            result,
            ops,
        ))
    }
    fn expr(&mut self, e: &mut Expr, bind: Option<&str>) -> Result<()> {
        match e {
            Expr::Call { callee, args } if callee.starts_with("#new:") => {
                *e = self.init(
                    bind.ok_or_else(|| err("同期型は let に束縛してください"))?,
                    callee,
                    args,
                )?;
            }
            Expr::MethodCall {
                receiver,
                method,
                args,
                type_args,
                ..
            } => {
                let n = name(receiver).unwrap_or_default();
                let special = self.special.get(&n).cloned();
                if !type_args.is_empty() && special.is_some() {
                    return Err(err("同期操作に型引数は不要です"));
                }
                if special.is_some() {
                    self.access(&n, false)?;
                }
                match special {
                    Some(Special::Atomic(t)) => *e = self.atomic(&n, t, method, args)?,
                    Some(Special::Scope) => {
                        *e = self.spawn(
                            &n,
                            method,
                            args,
                            bind.ok_or_else(|| err("spawn は文または let に限定されます"))?,
                        )?
                    }
                    Some(Special::Job) => {
                        if self.worker || self.depth != 0 || method != "join" || !args.is_empty() {
                            return Err(err("join はスコープ直下で 1 回だけ使用できます"));
                        }
                        let i = self
                            .jobs
                            .iter()
                            .position(|j| j.handle == n)
                            .ok_or_else(|| err("二重 join はできません"))?;
                        let j = self.jobs.remove(i);
                        *e = self.op(
                            Kind::Join(j.owned.filter(|_| j.result == list())),
                            j.result,
                            vec![var(&n)],
                        );
                    }
                    Some(Special::Channel) => {
                        if self.locked {
                            return Err(err("ロック中の Channel 待機は禁止です"));
                        }
                        *e = match (method.as_str(), args.as_mut_slice()) {
                            ("send", [a]) => {
                                self.expr(a, None)?;
                                if self.ty(a)? != V::Int {
                                    return Err(err("Channel<int> には int が必要です"));
                                }
                                self.op(Kind::Send, V::Void, vec![var(&n), a.clone()])
                            }
                            ("receive", []) => self.op(Kind::Receive, V::Int, vec![var(&n)]),
                            ("close", []) => self.op(Kind::Close, V::Void, vec![var(&n)]),
                            _ => return Err(err("Channel の操作が不正です")),
                        };
                    }
                    Some(Special::Mutex(t)) => {
                        if self.locked || method != "withLock" || args.len() != 1 {
                            return Err(err(
                                "withLock を使用してください。ロックのネストは禁止です",
                            ));
                        }
                        let cb = self.callback(&args[0], Some(t), true, true)?;
                        let mut ops = vec![var(&n)];
                        ops.extend(cb.captures.iter().map(|(n, _)| var(n)));
                        *e = self.op(Kind::Lock(cb.clone()), cb.result, ops);
                    }
                    Some(Special::Pool) => *e = self.batch(&n, method, args)?,
                    None if n == "Parallel"
                        || method.starts_with("parallel")
                            && args.iter().any(|e| matches!(e, Expr::Arrow { .. })) =>
                    {
                        *e = self.batch(&n, method, args)?
                    }
                    None => {
                        if self.worker {
                            let allowed = matches!(method.as_str(), "length" | "at")
                                && matches!(
                                    self.lookup(&n)?,
                                    V::String | V::Array { .. } | V::ListInstance { .. }
                                )
                                || self.writable.contains(&n)
                                    && matches!(
                                        method.as_str(),
                                        "add" | "pop" | "remove" | "reserve"
                                    );
                            if !allowed {
                                return Err(err("子で this、DI、未検証の呼び出しは使用できません"));
                            }
                        }
                        if !n.is_empty() && !matches!(method.as_str(), "length" | "at") {
                            self.access(&n, true)?;
                        }
                        self.expr(receiver, None)?;
                        for a in args {
                            self.expr(a, None)?;
                        }
                    }
                }
            }
            Expr::Variable { name, .. } => {
                if self.special.contains_key(name) {
                    return Err(err(
                        "同期型・スコープ・ハンドルのコピーや持ち出しは禁止です",
                    ));
                }
                // Parent calls can transfer or alias a value, even through a nested expression.
                self.access(name, !self.worker)?;
            }
            Expr::Assign { name, value } => {
                if self.special.contains_key(name) {
                    return Err(err("同期型の再代入はできません"));
                }
                self.access(name, true)?;
                self.expr(value, None)?;
                if self.worker
                    && (!self.writable.contains(name)
                        || self.ty(value)? != self.lookup(name)?
                        || !scalar(&self.lookup(name)?))
                {
                    return Err(err("子の代入先または型が不正です"));
                }
            }
            Expr::Binary { op, left, right } => {
                self.expr(left, None)?;
                if op == "&&" || op == "||" {
                    self.depth += 1;
                    self.expr(right, None)?;
                    self.depth -= 1;
                } else {
                    self.expr(right, None)?;
                }
            }
            Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } => {
                self.expr(cond, None)?;
                self.depth += 1;
                self.expr(then_expr, None)?;
                self.expr(else_expr, None)?;
                self.depth -= 1;
            }
            Expr::Field { object, .. } => self.expr(object, None)?,
            Expr::Index { object, index } => {
                self.expr(object, None)?;
                self.expr(index, None)?;
            }
            Expr::IndexAssign {
                object,
                index,
                value,
            } => {
                let n = name(object)?;
                self.access(&n, true)?;
                if self.worker && !self.writable.contains(&n) {
                    return Err(err("読み取り専用です"));
                }
                self.expr(object, None)?;
                self.expr(index, None)?;
                self.expr(value, None)?;
            }
            Expr::New {
                region: None,
                struct_fields,
                entries,
                field_map: None,
                ..
            } if !self.worker => {
                for (_, v) in struct_fields {
                    self.expr(v, None)?;
                }
                for (k, v) in entries {
                    self.expr(k, None)?;
                    self.expr(v, None)?;
                }
            }
            Expr::Call { callee, args } => {
                if callee == "#setField" {
                    let Some(Expr::Field { object, .. }) = args.first() else {
                        return Err(err("不正な代入"));
                    };
                    let n = name(object)?;
                    self.access(&n, true)?;
                    if self.worker && !self.writable.contains(&n) {
                        return Err(err("読み取り専用です"));
                    }
                } else if super::references::operation(callee)
                    || self.worker
                        && Numeric::named(callee).is_none()
                        && !matches!(callee.as_str(), "#not" | "#neg")
                {
                    return Err(err("並行処理内の参照操作・FFI は使用できません"));
                }
                for a in args {
                    self.expr(a, None)?;
                }
            }
            Expr::ArrayLit { elements } if !self.worker => {
                for a in elements {
                    self.expr(a, None)?;
                }
            }
            Expr::This if !self.worker => {}
            Expr::Int(_) | Expr::Number(_) | Expr::Bool(_) | Expr::String(_) => {}
            _ => return Err(err("並行処理で安全性を確認できない式です")),
        }
        Ok(())
    }
    fn block(&mut self, b: &mut Block) -> Result<()> {
        for (i, s) in b.stmts.iter_mut().enumerate() {
            self.stmt(s)
                .map_err(|d| d.located(self.class, b.spans.get(i).copied()))?;
        }
        Ok(())
    }
    fn nested(&mut self, b: &mut Block) -> Result<()> {
        let saved = (
            self.locals.clone(),
            self.special.clone(),
            self.owners.clone(),
            self.writable.clone(),
        );
        self.depth += 1;
        self.block(b)?;
        self.depth -= 1;
        (self.locals, self.special, self.owners, self.writable) = saved;
        Ok(())
    }
    fn stmt(&mut self, s: &mut Stmt) -> Result<()> {
        match s {
            Stmt::Expr(Expr::MethodCall {
                receiver,
                method,
                args,
                ..
            }) if method == "scope" && name(receiver).is_ok_and(|n| n == "Thread") => {
                if self.worker || self.scope.is_some() || self.depth != 0 {
                    return Err(err("Thread.scope はメソッド直下に置いてください"));
                }
                let [
                    Expr::Arrow {
                        params,
                        is_async: false,
                        body,
                    },
                ] = args.as_mut_slice()
                else {
                    return Err(err("Thread.scope(scope => { ... }) を指定してください"));
                };
                let [p] = params.as_slice() else {
                    return Err(err("Thread.scope には引数が 1 つ必要です"));
                };
                let n = &p.name;
                let saved = (
                    self.locals.clone(),
                    self.special.clone(),
                    self.owners.clone(),
                );
                self.outer = self
                    .locals
                    .keys()
                    .chain(self.params.keys())
                    .cloned()
                    .collect();
                if self.outer.contains(n) {
                    return Err(err("スコープ名が重複しています"));
                }
                self.scope = Some(n.clone());
                self.special.insert(n.clone(), Special::Scope);
                self.locals.insert(n.clone(), opaque("scope"));
                self.block(body)?;
                let start = self.op(Kind::Init("scope".into()), opaque("scope"), vec![]);
                let finish = self.op(Kind::Finish, V::Void, vec![var(n)]);
                let mut block = body.as_ref().clone();
                block.stmts.insert(
                    0,
                    Stmt::Let {
                        name: n.clone(),
                        init: Some(start),
                        type_ann: None,
                    },
                );
                if let Some(span) = block.spans.first().copied() {
                    block.spans.insert(0, span);
                }
                block.stmts.push(Stmt::Expr(finish));
                self.jobs.clear();
                self.scope = None;
                (self.locals, self.special, self.owners) = saved;
                *s = Stmt::Block(block);
            }
            Stmt::Let {
                name,
                init: Some(e),
                type_ann,
            } => {
                if self.locals.contains_key(name)
                    || self.params.contains_key(name)
                    || name == "this"
                {
                    return Err(err("ローカル名の重複です"));
                }
                if let Expr::Variable { name, .. } = e {
                    self.access(name, true)?;
                }
                self.expr(e, Some(name))?;
                let t = self.ty(e)?;
                if self.worker
                    && let Some(annotation) = type_ann
                    && super::types::resolve_type_ref(self.di, annotation)? != t
                {
                    return Err(err("子の型注釈が初期値と一致しません"));
                }
                if t == V::Void || self.worker && !scalar(&t) {
                    return Err(err("この値をローカルに保存できません"));
                }
                if matches!(
                    t,
                    V::Ref(_) | V::MutRef(_) | V::Slice(_) | V::View(_) | V::Ptr(_)
                ) {
                    return Err(err("参照を保持するメソッドと並行処理を分けてください"));
                }
                if matches!(e, Expr::New { region: None, .. } | Expr::ArrayLit { .. })
                    || scalar(&t)
                    || matches!(e,Expr::Call{callee,..} if callee.starts_with("#parallel:")&&t==list())
                {
                    self.owners.insert(name.clone());
                }
                if self.worker {
                    self.writable.insert(name.clone());
                }
                self.locals.insert(name.clone(), t);
            }
            Stmt::Expr(e) => {
                let anon = format!("#job{}", self.di.parallel.len());
                let target = matches!(e,Expr::MethodCall{method,..} if method.starts_with("spawn"))
                    .then_some(anon.as_str());
                self.expr(e, target)?;
                if self.worker {
                    self.ty(e)?;
                }
            }
            Stmt::Return(e) if !self.worker => {
                self.expr(e, None)?;
                if let Some(n) = &self.scope {
                    let finish = self.op(Kind::Finish, V::Void, vec![var(n)]);
                    *s = Stmt::Block(Block {
                        stmts: vec![Stmt::Expr(finish), s.clone()],
                        spans: vec![],
                    });
                }
            }
            Stmt::Throw(Expr::New {
                type_name,
                struct_fields,
                ..
            }) => {
                if !safe_struct(self.di, type_name) {
                    return Err(err("並行処理のエラーには数値 struct を使用してください"));
                }
                for (_, e) in struct_fields {
                    self.expr(e, None)?;
                }
                self.di.decorator_artifacts.errors.insert(type_name.clone());
                if let Stmt::Throw(e) = s {
                    self.ty(e)?;
                }
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                self.expr(cond, None)?;
                if self.ty(cond)? != V::Bool {
                    return Err(err("条件は boolean が必要です"));
                }
                self.nested(then_branch)?;
                if let Some(b) = else_branch {
                    self.nested(b)?;
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => {
                let saved = (
                    self.locals.clone(),
                    self.writable.clone(),
                    self.special.clone(),
                    self.owners.clone(),
                );
                self.depth += 1;
                if let Some(init) = init {
                    self.stmt(init)?;
                }
                if let Some(e) = cond {
                    self.expr(e, None)?;
                    if self.ty(e)? != V::Bool {
                        return Err(err("条件は boolean が必要です"));
                    }
                }
                if let Some(e) = step {
                    self.expr(e, None)?;
                    self.ty(e)?;
                }
                self.nested(body)?;
                (self.locals, self.writable, self.special, self.owners) = saved;
                self.depth -= 1;
            }
            Stmt::Block(b) => self.nested(b)?,
            _ => return Err(err("並行処理と組み合わせられない文です")),
        }
        Ok(())
    }
}
