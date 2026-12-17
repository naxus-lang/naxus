//! A bounded FIFO per lexical group. The current item stays at the head
//! until it yields (move to tail) or completes (remove). Every suspension
//! has a statically known target, so no function pointer escapes the frame.
use super::*;
pub(super) struct Group {
    // Group, lane count and dispatch block for a shared task body.
    pub batch: Option<(i64, i64, usize)>,
    pub prelude: usize,
    pub first: usize,
    pub failures: Vec<(usize, usize, usize)>,
}
impl FnEmit<'_> {
    pub(super) fn resume_pointer(&mut self, ptr: String) -> String {
        if !ptr.starts_with("%async.saved.") {
            return ptr;
        }
        let result = self.fresh_tmp();
        self.emit_line(format!("  {result} = load ptr, ptr {ptr}, align 8"));
        result
    }
    pub(super) fn resume_op(
        &mut self,
        op: &str,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        if op == "#resume:yield" || op == "#resume:boundary" {
            return Ok((String::new(), ValType::Void));
        }
        if matches!(op, "#resume:load" | "#resume:store") {
            let [Expr::Variable { name, .. }, lane, rest @ ..] = args else {
                return Err("invalid task buffer".into());
            };
            let Some((base, ValType::Array { len, .. })) = self.local_allocas.get(name).cloned()
            else {
                return Err("missing task buffer".into());
            };
            let index = match lane {
                Expr::Int(n) if (0..i64::from(len)).contains(n) => n.to_string(),
                Expr::Call { callee, args } if callee == "#resume:index" => {
                    let Some((id, width, _)) = self.group.as_ref().and_then(|g| g.batch) else {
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
        let mut ids = vec![];
        for arg in args {
            let Expr::Int(id) = arg else {
                return Err("invalid resume operand".into());
            };
            ids.push(*id);
        }
        let [group, task, ..] = ids.as_slice() else {
            return Err("invalid resume group".into());
        };
        let g = format!("async.{group}");
        let t = format!("{g}.{task}");
        match op {
            "#resume:group" | "#resume:batch" => {
                let batch = op == "#resume:batch";
                // A runnable lane occurs exactly once. Encode its continuation
                // in the queue item as pc * width + lane. Initial pc is zero.
                let states = if batch { (ids[2] + 1) * task } else { 0 };
                if states > i64::from(u32::MAX) {
                    return Err("Task の中断位置が多すぎます".into());
                }
                let small = batch && states <= 256;
                let item = if small { "i8" } else { "i32" };
                if self.group.is_some() {
                    return Err("入れ子の中断グループには対応していません".into());
                }
                self.group = Some(Box::new(Group {
                    batch: None,
                    prelude: self.cur_block,
                    first: self.local_mark(),
                    failures: vec![],
                }));
                self.entry_allocas
                    .push(format!("  %{g}.queue = alloca [{task} x {item}], align 4"));
                if batch {
                    self.entry_allocas
                        .push(format!("  %{g}.0.pc = alloca i32, align 4"));
                }
                for i in 0..*task {
                    if !batch {
                        self.entry_allocas
                            .push(format!("  %{g}.{i}.pc = alloca i32, align 4"));
                        self.emit_line(format!("  store i32 0, ptr %{g}.{i}.pc"));
                    }
                    self.emit_line(format!(
                        "  %{g}.slot.{i} = getelementptr {item}, ptr %{g}.queue, i32 {i}"
                    ));
                    self.emit_line(format!("  store {item} {i}, ptr %{g}.slot.{i}"));
                }
                for (n, v) in [("head", 0), ("tail", 0), ("live", *task)] {
                    self.entry_allocas
                        .push(format!("  %{g}.{n} = alloca i32, align 4"));
                    self.emit_line(format!("  store i32 {v}, ptr %{g}.{n}"));
                }
                self.emit_line(format!("  br label %{g}.poll"));
                self.start_block(format!("{g}.poll"));
                self.emit_line(format!("  %{g}.remaining = load i32, ptr %{g}.live"));
                self.emit_line(format!("  %{g}.empty = icmp eq i32 %{g}.remaining, 0"));
                self.emit_line(format!(
                    "  br i1 %{g}.empty, label %{g}.exit, label %{g}.pop"
                ));
                self.start_block(format!("{g}.pop"));
                self.emit_line(format!("  %{g}.h = load i32, ptr %{g}.head"));
                self.emit_line(format!(
                    "  %{g}.p = getelementptr {item}, ptr %{g}.queue, i32 %{g}.h"
                ));
                if batch {
                    if small {
                        self.emit_line(format!("  %{g}.byte = load i8, ptr %{g}.p"));
                        self.emit_line(format!("  %{g}.item = zext i8 %{g}.byte to i32"));
                    } else {
                        self.emit_line(format!("  %{g}.item = load i32, ptr %{g}.p"));
                    }
                    self.emit_line(format!("  %{g}.id = urem i32 %{g}.item, {task}"));
                    self.emit_line(format!("  %{g}.pc = udiv i32 %{g}.item, {task}"));
                    self.emit_line(format!("  store i32 %{g}.pc, ptr %{g}.0.pc"));
                } else {
                    self.emit_line(format!("  %{g}.id = load i32, ptr %{g}.p"));
                }
                self.emit_line(format!("  %{g}.inc = add i32 %{g}.h, 1"));
                self.emit_line(format!("  %{g}.next = urem i32 %{g}.inc, {task}"));
                self.emit_line(format!("  store i32 %{g}.next, ptr %{g}.head"));
                if batch {
                    self.group.as_mut().unwrap().batch = Some((*group, *task, self.cur_block));
                    self.emit_line(format!("  %{g}.index = zext i32 %{g}.id to i64"));
                    self.emit_line(format!("  br label %{g}.0.poll"));
                } else {
                    let cases = (0..*task)
                        .map(|i| format!("i32 {i}, label %{g}.{i}.poll"))
                        .collect::<Vec<_>>()
                        .join(" ");
                    self.emit_line(format!("  switch i32 %{g}.id, label %{g}.exit [ {cases} ]"));
                }
                self.start_block(format!("{g}.push"));
                self.emit_line(format!("  %{g}.back = load i32, ptr %{g}.tail"));
                self.emit_line(format!(
                    "  %{g}.dest = getelementptr {item}, ptr %{g}.queue, i32 %{g}.back"
                ));
                let source = if batch {
                    self.emit_line(format!("  %{g}.resume = load i32, ptr %{g}.0.pc"));
                    self.emit_line(format!("  %{g}.offset = mul i32 %{g}.resume, {task}"));
                    self.emit_line(format!("  %{g}.packed = add i32 %{g}.offset, %{g}.id"));
                    if small {
                        self.emit_line(format!("  %{g}.short = trunc i32 %{g}.packed to i8"));
                        "short"
                    } else {
                        "packed"
                    }
                } else {
                    "id"
                };
                self.emit_line(format!("  store {item} %{g}.{source}, ptr %{g}.dest"));
                self.emit_line(format!("  %{g}.plus = add i32 %{g}.back, 1"));
                self.emit_line(format!("  %{g}.end = urem i32 %{g}.plus, {task}"));
                self.emit_line(format!("  store i32 %{g}.end, ptr %{g}.tail"));
                self.emit_line(format!("  br label %{g}.poll"));
            }
            "#resume:task" => {
                self.start_block(format!("{t}.poll"));
                self.emit_line(format!("  %{t}.state = load i32, ptr %{t}.pc"));
                let cases = (1..=ids[2])
                    .map(|i| format!("i32 {i}, label %{t}.resume.{i}"))
                    .collect::<Vec<_>>()
                    .join(" ");
                self.emit_line(format!(
                    "  switch i32 %{t}.state, label %{t}.start [ {cases} ]"
                ));
                self.start_block(format!("{t}.start"));
            }
            "#resume:pause" => {
                self.emit_line(format!("  store i32 {}, ptr %{t}.pc", ids[2]));
                self.emit_line(format!("  br label %{g}.push"));
                self.start_block(format!("{t}.resume.{}", ids[2]));
            }
            "#resume:wait" => {
                let pc = ids[2];
                let target = ids[3];
                self.emit_line(format!("  br label %{t}.resume.{pc}"));
                self.start_block(format!("{t}.resume.{pc}"));
                self.emit_line(format!("  store i32 {pc}, ptr %{t}.pc"));
                self.emit_line(format!(
                    "  %{t}.check.{pc} = load i32, ptr %{g}.{target}.pc"
                ));
                self.emit_line(format!(
                    "  %{t}.ready.{pc} = icmp eq i32 %{t}.check.{pc}, -1"
                ));
                self.emit_line(format!(
                    "  br i1 %{t}.ready.{pc}, label %{t}.continue.{pc}, label %{g}.push"
                ));
                self.start_block(format!("{t}.continue.{pc}"));
            }
            "#resume:done" | "#resume:notify" => {
                // Only an individually awaited child has a reader for its
                // completed state. Task.all needs just the remaining count.
                if op == "#resume:notify" {
                    self.emit_line(format!("  store i32 -1, ptr %{t}.pc"));
                }
                let end = self.local_mark();
                let plan = self.group.as_mut().unwrap();
                for failure in plan
                    .failures
                    .iter_mut()
                    .rev()
                    .take_while(|(_, _, task)| *task == usize::MAX)
                {
                    failure.2 = end;
                }
                self.emit_line(format!("  %{t}.left = sub i32 %{g}.remaining, 1"));
                self.emit_line(format!("  store i32 %{t}.left, ptr %{g}.live"));
                self.emit_line(format!("  br label %{g}.poll"));
            }
            "#resume:join" => {
                self.finish_group()?;
                self.start_block(format!("{g}.exit"));
            }
            _ => return Err("invalid resume operation".into()),
        }
        Ok((String::new(), ValType::Void))
    }
}
