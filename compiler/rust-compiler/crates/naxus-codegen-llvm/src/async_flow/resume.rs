//! Dispatch expression markers and typed checkpoints to native execution.
use crate::*;
use naxus_syntax::resume::{self as marker, Resume};
impl FunctionEmitter<'_> {
    pub(crate) fn resume_pointer(&mut self, ptr: String) -> String {
        if !ptr.starts_with("%async.saved.") {
            return ptr;
        }
        let result = self.fresh_tmp();
        self.emit_line(format!("  {result} = load ptr, ptr {ptr}, align 8"));
        result
    }
    pub(crate) fn resume_op(
        &mut self,
        op: &str,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        if let (marker::POOL_DONE, [Expr::Int(id), active]) = (op, args) {
            let (alive, _) = self.emit_expr(active)?;
            let cond = self.fresh_tmp();
            self.emit_line(format!("  {cond} = icmp ne i8 {alive}, 0"));
            self.emit_line(format!(
                "  br i1 {cond}, label %async.{id}.complete, label %async.{id}.cancel"
            ));
            self.start_block(format!("async.{id}.cancel"));
            if self.flow.events {
                let frame = self.pool_storage().ok_or("missing subscription")?;
                self.emit_line(format!("  call i64 @nx_async_cmd(ptr %nx.events, i32 34, i64 0, i64 0, i64 0, ptr {frame},ptr null)"));
            }
            self.emit_line(format!("  br label %async.{id}.exit"));
            return Ok((String::new(), ValType::Void));
        }
        if op == marker::POOL {
            self.pool_start(args)?;
            return Ok((String::new(), ValType::Void));
        }
        if let (marker::INPUT, [Expr::Int(id)]) = (op, args) {
            let value = self.fresh_tmp();
            self.emit_line(format!("  {value} = load i64, ptr %async.{id}.arg"));
            return Ok((value, ValType::Int));
        }
        if let (marker::CANCEL, [Expr::String(key)]) = (op, args) {
            if self.flow.events
                && self
                    .body
                    .allocas()
                    .iter()
                    .any(|s| s.starts_with(&format!("  %rx.{key} = ")))
            {
                self.emit_line(format!("  call i64 @nx_async_cmd(ptr %nx.events, i32 34, i64 0, i64 0, i64 0, ptr %rx.{key},ptr null)"));
            }
            return Ok((String::new(), ValType::Void));
        }
        if op == marker::DYNAMIC {
            self.dynamic_start(args)?;
            return Ok((String::new(), ValType::Void));
        }
        if let (marker::LANE, [Expr::Int(id)]) = (op, args) {
            return Ok((format!("%async.{id}.index"), ValType::Int));
        }
        if matches!(op, marker::YIELD | marker::BOUNDARY) && args.is_empty() {
            return Ok((String::new(), ValType::Void));
        }
        if matches!(op, marker::LOAD | marker::STORE) {
            let [Expr::Variable { name, .. }, lane, rest @ ..] = args else {
                return Err("invalid task buffer".into());
            };
            if rest.len() != usize::from(op == marker::STORE) {
                return Err("invalid task buffer operands".into());
            }
            let Some((base, ValType::Array { len, .. })) = self.local_allocas.get(name).cloned()
            else {
                return Err("missing task buffer".into());
            };
            let index = match lane {
                Expr::Int(n) if (0..i64::from(len)).contains(n) => n.to_string(),
                Expr::Call { callee, args } if callee == marker::INDEX => {
                    let Some((id, width, _)) = self.flow.group.as_ref().and_then(|g| g.batch)
                    else {
                        return Err("missing task dispatch".into());
                    };
                    if width != i64::from(len)
                        || !matches!(args.as_slice(),[Expr::Int(n)] if *n==id)
                    {
                        return Err("invalid task dispatch".into());
                    }
                    format!("%async.{id}.index")
                }
                _ => return Err("invalid task index".into()),
            };
            let ptr = self.fresh_tmp();
            self.emit_line(format!(
                "  {ptr} = getelementptr i64, ptr {base}, i64 {index}"
            ));
            if let [value] = rest {
                let (v, ty) = self.emit_expr(value)?;
                if ty != ValType::Int {
                    return Err("Task の結果型は int が必要です".into());
                }
                self.store_val(&ptr, ty, &v)?;
                return Ok((String::new(), ValType::Void));
            }
            let value = self.fresh_tmp();
            self.emit_line(format!("  {value} = load i64, ptr {ptr}, align 8"));
            return Ok((value, ValType::Int));
        }
        let (group, operation) = Resume::decode(op, args)?;
        let active = self.flow.group.as_ref().map(|g| g.event_group.0 as usize);
        let expected = match operation {
            Resume::Group { .. } | Resume::Batch { .. } => None,
            Resume::Nested { outer, .. } => Some(outer),
            _ => Some(group),
        };
        if active != expected {
            return Err("中断グループの階層が一致しません".into());
        }
        let g = format!("async.{group}");
        match operation {
            Resume::Group { width, .. }
            | Resume::Nested { width, .. }
            | Resume::Batch { width, .. } => {
                self.start_queue(group, width, operation)?;
            }
            Resume::Task { lane, checkpoints } => {
                let t = format!("{g}.{lane}");
                self.start_block(format!("{t}.poll"));
                self.emit_line(format!("  %{t}.state = load i32, ptr %{t}.pc"));
                let cases = (1..=checkpoints)
                    .map(|i| format!("i32 {i}, label %{t}.resume.{i}"))
                    .collect::<Vec<_>>()
                    .join(" ");
                self.emit_line(format!(
                    "  switch i32 %{t}.state, label %{t}.start [ {cases} ]"
                ));
                self.start_block(format!("{t}.start"));
            }
            Resume::Pause { lane, pc } => {
                let t = format!("{g}.{lane}");
                self.emit_line(format!("  store i32 {pc}, ptr %{t}.pc"));
                let target = if std::mem::take(&mut self.flow.park_next) {
                    if self.pool_storage().is_some() {
                        "park"
                    } else {
                        "poll"
                    }
                } else {
                    "push"
                };
                self.emit_line(format!("  br label %{g}.{target}"));
                self.start_block(format!("{t}.resume.{pc}"));
                self.check_winner();
            }
            Resume::Wait { lane, pc, target } => {
                let t = format!("{g}.{lane}");
                // The executor is single-threaded. Registration and the
                // completion check cannot race with another child.
                self.emit_line(format!(
                    "  %{t}.check.{pc} = load i32, ptr %{g}.{target}.pc"
                ));
                self.emit_line(format!(
                    "  %{t}.ready.{pc} = icmp eq i32 %{t}.check.{pc}, -1"
                ));
                self.emit_line(format!(
                    "  br i1 %{t}.ready.{pc}, label %{t}.resume.{pc}, label %{t}.park.{pc}"
                ));
                self.start_block(format!("{t}.park.{pc}"));
                self.emit_line(format!("  store i32 {pc}, ptr %{t}.pc"));
                self.emit_line(format!("  store i32 {target}, ptr %{g}.waiting"));
                self.emit_line(format!("  br label %{g}.poll"));
                self.start_block(format!("{t}.resume.{pc}"));
            }
            Resume::Done { lane } | Resume::Notify { lane, .. } => {
                let t = format!("{g}.{lane}");
                // Only an individually awaited child has a reader for its
                // completed state. Task.all needs just the remaining count.
                if let Resume::Notify { parent, .. } = operation {
                    self.emit_line(format!("  store i32 -1, ptr %{t}.pc"));
                    let width = parent + 1;
                    self.emit_line(format!("  %{t}.waiting = load i32, ptr %{g}.waiting"));
                    self.emit_line(format!("  %{t}.match = icmp eq i32 %{t}.waiting, {lane}"));
                    self.emit_line(format!(
                        "  br i1 %{t}.match, label %{t}.wake, label %{t}.complete"
                    ));
                    self.start_block(format!("{t}.wake"));
                    self.emit_line(format!("  store i32 -1, ptr %{g}.waiting"));
                    self.emit_line(format!("  %{t}.tail = load i32, ptr %{g}.tail"));
                    self.emit_line(format!(
                        "  %{t}.dest = getelementptr i32, ptr %{g}.queue, i32 %{t}.tail"
                    ));
                    self.emit_line(format!("  store i32 {parent}, ptr %{t}.dest"));
                    self.emit_line(format!("  %{t}.next = add i32 %{t}.tail, 1"));
                    self.emit_line(format!("  %{t}.wrap = urem i32 %{t}.next, {width}"));
                    self.emit_line(format!("  store i32 %{t}.wrap, ptr %{g}.tail"));
                    self.emit_line(format!("  br label %{t}.complete"));
                    self.start_block(format!("{t}.complete"));
                }
                let end = self.local_mark();
                self.flow
                    .group
                    .as_mut()
                    .ok_or("missing task group")?
                    .finish_task(end);
                self.emit_line(format!("  %{t}.left = sub i32 %{g}.remaining, 1"));
                self.emit_line(format!("  store i32 %{t}.left, ptr %{g}.live"));
                self.emit_line(format!("  br label %{g}.poll"));
            }
            Resume::Complete { .. } => {
                self.emit_line(format!("  %{g}.left = sub i64 %{g}.remaining, 1"));
                self.emit_line(format!("  store i64 %{g}.left, ptr %{g}.live"));
                self.emit_line(format!("  br label %{g}.poll"));
            }
            Resume::Join { .. } => {
                let dynamic = self
                    .flow
                    .group
                    .as_ref()
                    .is_some_and(|p| p.dynamic.is_some())
                    && self.pool_storage().is_none();
                self.finish_group()?;
                self.start_block(format!("{g}.exit"));
                if dynamic {
                    self.emit_line(format!("  call void @free(ptr %{g}.storage)"));
                    self.emit_line(format!("  br label %{g}.end"));
                    self.start_block(format!("{g}.end"));
                }
            }
        }
        Ok((String::new(), ValType::Void))
    }
}
