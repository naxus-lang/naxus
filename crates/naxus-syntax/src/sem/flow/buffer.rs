//! Bounded, cooperative delivery. No background worker: join, complete or
//! nextAsync drains pending values. The ring never holds a borrowed payload.
use super::reactive::{Site, assign, binary, guard};
use super::*;

#[derive(Clone)]
enum Overflow {
    Oldest,
    Newest,
    Error,
    Wait,
}
#[derive(Clone)]
pub(super) struct Buffer {
    pub(super) array: String,
    pub(super) start: String,
    pub(super) count: String,
    limit: i64,
    overflow: Overflow,
    pub(super) width: i64,
    pub(super) switch: bool,
    initialized: String,
    pub(super) job: Option<(MethodDecl, bool)>,
}
impl Buffer {
    pub(super) fn batch(&self) -> bool {
        matches!(self.job, Some((_, true)))
    }
    pub(super) fn cancel(&self) -> Stmt {
        Stmt::Expr(Expr::Call {
            callee: "#resume:cancel".into(),
            args: vec![Expr::String(self.array.clone())],
        })
    }
    pub(super) fn waits(&self) -> bool {
        matches!(self.overflow, Overflow::Wait)
    }
    pub(super) fn advance(&self) -> Stmt {
        assign(
            &self.start,
            binary(
                binary(var(&self.start), "+", Expr::Int(1)),
                "%",
                Expr::Int(self.limit),
            ),
        )
    }
    fn store(&self, index: Expr, value: Expr) -> Stmt {
        Stmt::Expr(Expr::IndexAssign {
            object: Box::new(var(&self.array)),
            index: Box::new(index),
            value: Box::new(value),
        })
    }
    pub(super) fn push(&self, value: Expr, active: &str) -> Stmt {
        let end = binary(
            binary(var(&self.start), "+", var(&self.count)),
            "%",
            Expr::Int(self.limit),
        );
        let write = vec![
            self.store(end, value.clone()),
            assign(&self.count, binary(var(&self.count), "+", Expr::Int(1))),
        ];
        let full = match self.overflow {
            Overflow::Oldest => vec![self.store(var(&self.start), value), self.advance()],
            Overflow::Newest => vec![],
            Overflow::Error => vec![
                assign(active, Expr::Bool(false)),
                Stmt::Throw(Expr::New {
                    type_name: "ReactiveError".into(),
                    region: None,
                    type_args: vec![],
                    struct_fields: vec![("code".into(), Expr::Int(1))],
                    field_map: None,
                    entries: vec![],
                    span: None,
                }),
            ],
            Overflow::Wait => vec![],
        };
        guard(
            var(active),
            vec![Stmt::If {
                cond: binary(var(&self.count), "<", Expr::Int(self.limit)),
                then_branch: block(write),
                else_branch: (!full.is_empty()).then(|| block(full)),
            }],
        )
    }
}
impl Lower<'_> {
    pub(super) fn buffer(&mut self, options: &Expr, out: &mut Vec<Stmt>) -> Result<Buffer> {
        let Expr::AnonStructLit { fields } = options else {
            return Err(err("非同期購読には容量と満杯時の動作を指定してください"));
        };
        let mut capacity = None;
        let mut policy = None;
        let mut concurrency = None;
        for (field, value) in fields {
            match (field.as_str(), value) {
                ("capacity", Expr::Int(n)) if capacity.is_none() && (1..=1024).contains(n) => {
                    capacity = Some(*n)
                }
                ("concurrency", Expr::Int(n))
                    if concurrency.is_none() && (1..=1024).contains(n) =>
                {
                    concurrency = Some(*n)
                }
                ("overflow", Expr::Field { object, field })
                    if policy.is_none()
                        && matches!(&**object,Expr::Variable{name,..} if name=="Overflow") =>
                {
                    policy = Some(field.as_str())
                }
                _ => {
                    return Err(err(
                        "capacity は 1〜1024、concurrency は 1〜1024、overflow は Overflow の値を指定してください",
                    ));
                }
            }
        }
        let mut limit = capacity.ok_or_else(|| err("capacity が必要です"))?;
        let overflow = match policy {
            Some("DropOldest") => Overflow::Oldest,
            Some("DropNewest") => Overflow::Newest,
            Some("Latest") => {
                limit = 1;
                Overflow::Oldest
            }
            Some("Wait") => Overflow::Wait,
            Some("Error") | None if self.di.structs.contains_key("ReactiveError") => {
                Overflow::Error
            }
            _ => {
                return Err(err(
                    "Overflow の設定を確認してください。Error には ReactiveError の import が必要です",
                ));
            }
        };
        let array = self.fresh();
        out.push(bind(
            array.clone(),
            Expr::ArrayLit {
                elements: vec![Expr::Int(0); limit as usize],
            },
            Some(TypeRef {
                name: "Array".into(),
                type_args: vec!["int".into(), limit.to_string()],
            }),
        ));
        let start = self.fresh();
        let count = self.fresh();
        out.push(bind(start.clone(), Expr::Int(0), None));
        out.push(bind(count.clone(), Expr::Int(0), None));
        Ok(Buffer {
            array,
            start,
            count,
            limit,
            overflow,
            width: concurrency.unwrap_or(1).min(limit),
            switch: false,
            initialized: self.flag(out, Expr::Int(0)),
            job: None,
        })
    }
    pub(super) fn configure_batch(&self, q: &mut Buffer, f: &Closure, forward: bool) -> Result<()> {
        if q.width == 1 && !forward {
            return Ok(());
        }
        let bad = || {
            err(
                "並行購読は x => this.method(x) と、int を受け取る同一クラスのスカラー Future が必要です",
            )
        };
        let [Stmt::Return(Expr::Call { callee, args })] = f.body.stmts.as_slice() else {
            return Err(bad());
        };
        let [
            call @ Expr::MethodCall {
                receiver,
                args: params,
                ..
            },
        ] = args.as_slice()
        else {
            return Err(bad());
        };
        if callee != "#await"
            || !matches!(**receiver, Expr::This)
            || !matches!(params.as_slice(),[Expr::Variable{name,..}] if *name==f.params[0].name)
        {
            return Err(bad());
        }
        let m = self.method(call).ok_or_else(bad)?;
        if self.group
            || !m.is_async
            || !m.decorators.is_empty()
            || !self.class.decorators.is_empty()
            || !matches!(m.params.as_slice(),[p] if p.type_name=="int")
            || !matches!(async_result(&m), "int" | "boolean" | "double")
            || !matches!(f.params[0].type_name.as_str(), "" | "int")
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
        q.job = Some((m, forward));
        Ok(())
    }
    pub(super) fn pump(
        &mut self,
        site: &Site,
        input: Option<Expr>,
        out: &mut Vec<Stmt>,
    ) -> Result<()> {
        let q = site.queue.as_ref().unwrap();
        let (m, forward) = q.job.as_ref().unwrap();
        let mut body = vec![];
        if input.is_some() && q.switch {
            body.push(q.cancel());
            body.push(assign(&q.initialized, Expr::Int(0)));
        }
        let cmd = Expr::ArrayLit {
            elements: vec![
                Expr::Int(if input.is_some() { 1 } else { 2 }),
                input.unwrap_or(Expr::Int(0)),
                var(&q.initialized),
            ],
        };
        self.dynamic_group(
            m,
            cmd,
            Expr::Int(q.width),
            None,
            Some((site, *forward)),
            &mut body,
        )?;
        body.push(assign(&q.initialized, Expr::Int(1)));
        out.push(guard(var(&site.active), body));
        Ok(())
    }
    pub(super) fn drain(&mut self, site: &Site, env: &mut Env, out: &mut Vec<Stmt>) -> Result<()> {
        let Some(q) = &site.queue else { return Ok(()) };
        self.require_async()?;
        if q.batch() {
            return self.pump(site, None, out);
        }
        let read = Expr::Index {
            object: Box::new(var(&q.array)),
            index: Box::new(var(&q.start)),
        };
        let mut body = vec![];
        let value = self.save(&mut body, read, None);
        body.push(q.advance());
        body.push(assign(&q.count, binary(var(&q.count), "-", Expr::Int(1))));
        if q.job.is_some() {
            self.pump(site, Some(value), &mut body)?;
        } else {
            body.push(self.deliver(site, value, env)?);
        }
        out.push(guard(
            var(&site.active),
            vec![Stmt::For {
                init: None,
                cond: Some(binary(var(&q.count), ">", Expr::Int(0))),
                step: None,
                body: block(body),
            }],
        ));
        if q.job.is_some() {
            self.pump(site, None, out)?;
        }
        Ok(())
    }
}
