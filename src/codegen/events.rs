use super::*;
impl FnEmit<'_> {
    pub(super) fn event_op(
        &mut self,
        name: &str,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        let op = name[7..].parse::<i32>().map_err(|_| "invalid event")?;
        if !self.events {
            self.events = true;
            self.entry_allocas.push("  %nx.events = alloca i8".into());
        }
        let mut a = ["0", "0", "0", "null", "null"].map(String::from);
        for (i, arg) in args.iter().enumerate() {
            a[i] = self.emit_expr(arg)?.0;
        }

        if op == 11
            && let Some(group) = &self.group
        {
            let (id, spawn) = group.event_group;
            let dynamic = group.dynamic.is_some();
            let g = format!("async.{id}");
            let queue = if dynamic {
                format!("%{g}.storage")
            } else {
                format!("%{g}.queue")
            };
            let wait = if spawn {
                format!("%{g}.waiting")
            } else {
                "null".to_string()
            };
            if let Some(frame) = self.pool_storage() {
                a[3] = frame.clone();
                a[4] = frame;
                a[1] = format!("%{g}.index");
            } else {
                let poll = self
                    .blocks
                    .iter_mut()
                    .find(|b| b.label == format!("{g}.poll"))
                    .ok_or("missing event dispatcher")?;
                if !poll.insts[0].contains("@nx_async_wake") {
                    poll.insts.insert(0,format!("  call void @nx_async_wake(ptr {queue}, ptr %{g}.tail, ptr %{g}.live, ptr {wait}, i64 {}, i32 {})",group.width,i32::from(dynamic)));
                }
                a[1] = if dynamic {
                    format!("%{g}.index")
                } else {
                    let lane = self.fresh_tmp();
                    self.emit_line(format!("  {lane} = zext i32 %{g}.id to i64"));
                    lane
                };
                a[3] = queue;
            }
            self.park_next = true;
        }
        let v = self.fresh_tmp();
        let symbol = match op {
            25 | 32 => "nx_async_tls",
            22..=31 => "nx_async_net",
            _ => "nx_async_cmd",
        };
        self.emit_line(format!("  {v} = call i64 @{symbol}(ptr %nx.events, i32 {op}, i64 {}, i64 {}, i64 {}, ptr {}, ptr {})",a[0],a[1],a[2],a[3],a[4]));
        let ok = self.fresh_tmp();
        let code = self.fresh_tmp();

        self.emit_line(format!("  {ok} = icmp sge i64 {v}, 0"));
        let fail = self.fresh_label("event.failure");
        let next = self.fresh_label("event.ready");
        self.emit_line(format!("  br i1 {ok}, label %{next}, label %{fail}"));
        self.start_block(fail);
        self.emit_line(format!("  {code} = trunc i64 {v} to i32"));
        self.emit_line(format!("  store i32 {code}, ptr %nx.state"));
        self.unwind()?;
        self.start_block(next);
        match op {
            10 | 11 | 14 => {
                let b = self.fresh_tmp();
                self.emit_line(format!("  {b} = trunc i64 {v} to i8"));
                Ok((b, ValType::Bool))
            }
            29 => {
                let p = self.fresh_tmp();
                self.emit_line(format!("  {p} = inttoptr i64 {v} to ptr"));
                let ty = ValType::ListInstance {
                    element_type: "int".into(),
                    anon_element: None,
                };
                self.own_temp(&p, &ty);
                Ok((p, ty))
            }
            15 => {
                let p = self.fresh_tmp();
                self.emit_line(format!("  {p} = inttoptr i64 {v} to ptr"));
                self.own_temp(&p, &ValType::String);
                Ok((p, ValType::String))
            }
            9 | 12 | 16 | 17 | 18 | 19 | 30 => Ok((String::new(), ValType::Void)),
            _ => Ok((v, ValType::Int)),
        }
    }
}
impl FnEmit<'_> {
    pub(super) fn guard_op(
        &mut self,
        name: &str,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        if name == "#guard:pick" {
            let (flag, _) = self.emit_expr(&args[0])?;
            let merge = self.fresh_label("race.result");
            let bad = self.fresh_label("race.invalid");
            let labels: Vec<_> = args[1..]
                .iter()
                .map(|_| self.fresh_label("race.take"))
                .collect();
            self.emit_line(format!("  switch i64 {flag}, label %{bad} ["));
            for (i, label) in labels.iter().enumerate() {
                self.emit_line(format!("    i64 {}, label %{label}", i + 1));
            }
            self.emit_line("  ]".into());
            self.start_block(bad);
            self.emit_line("  unreachable".into());
            let mut incoming = Vec::new();
            let mut result = ValType::Void;
            for (arg, label) in args[1..].iter().zip(labels) {
                self.start_block(label);
                let (value, ty) = self.emit_expr(arg)?;
                if llvm_val_type(&ty) == "ptr"
                    && !self.give_away(arg, &value)
                    && !matches!(&ty,ValType::Struct(n) if !self.di.unwrap().ownership.needs_drop(n))
                {
                    return Err("race の結果には所有値が必要です".into());
                }
                result = ty;
                incoming.push(format!(
                    "[ {value}, %{} ]",
                    self.blocks[self.cur_block].label
                ));
                self.emit_line(format!("  br label %{merge}"));
            }
            self.start_block(merge);
            let value = self.fresh_tmp();
            self.emit_line(format!(
                "  {value} = phi {} {}",
                llvm_val_type(&result),
                incoming.join(", ")
            ));
            if llvm_val_type(&result) == "ptr" {
                self.own_temp(&value, &result);
            }
            return Ok((value, result));
        }
        if name == "#guard:end" {
            let (race, ptr, end) = self.guard.take().ok_or("missing task guard")?;
            if race {
                let (index, _) = self.emit_expr(&args[0])?;
                self.emit_line(format!("  store i64 {index}, ptr {ptr}"));
                if let Some(group) = &self.group
                    && self.events
                {
                    let id = group.event_group.0;
                    self.emit_line(format!("  call i64 @nx_async_cmd(ptr %nx.events, i32 21, i64 0, i64 0, i64 0, ptr %async.{id}.queue, ptr null)"));
                }
            }
            self.emit_line(format!("  br label %{end}"));
            self.start_block(end);
        } else {
            if self.guard.is_some() {
                return Err("race / allSettled の入れ子には対応していません".into());
            }
            let [Expr::Variable { name: key, .. }] = args else {
                return Err("missing task status".into());
            };
            let (ptr, _) = self
                .local_allocas
                .get(key)
                .cloned()
                .ok_or("missing status slot")?;
            self.guard = Some((
                name == "#guard:race",
                ptr,
                self.fresh_label("task.completed"),
            ));
            self.check_winner();
        }
        Ok((String::new(), ValType::Void))
    }
    pub(super) fn check_winner(&mut self) {
        if let Some((true, ptr, end)) = self.guard.clone() {
            let flag = self.fresh_tmp();
            let active = self.fresh_tmp();
            let next = self.fresh_label("race.active");
            self.emit_line(format!("  {flag} = load i64, ptr {ptr}"));
            self.emit_line(format!("  {active} = icmp eq i64 {flag}, 0"));
            self.emit_line(format!("  br i1 {active}, label %{next}, label %{end}"));
            self.start_block(next);
        }
    }
}
