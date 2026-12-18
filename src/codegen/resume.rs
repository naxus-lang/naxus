//! A bounded FIFO per lexical group. The current item stays at the head
//! until it yields (move to tail) or completes (remove). Every suspension
//! has a statically known target, so no function pointer escapes the frame.
use super::*;
pub(super) struct Group {
    pub width: String,
    pub event_group: (i64, bool),
    pub parent: Option<Box<Group>>,
    // Group, lane count and dispatch block for a shared task body.
    pub batch: Option<(i64, i64, usize)>,
    pub dynamic: Option<Dynamic>,
    pub prelude: usize,
    pub first: usize,
    pub failures: Vec<(usize, usize, usize)>,
}
pub(super) struct Dynamic {
    pub storage: String,
    pub slots: std::collections::HashMap<String, String>,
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
        if let ("#resume:pool_done", [Expr::Int(id), active]) = (op, args) {
            let (alive, _) = self.emit_expr(active)?;
            let cond = self.fresh_tmp();
            self.emit_line(format!("  {cond} = icmp ne i8 {alive}, 0"));
            self.emit_line(format!(
                "  br i1 {cond}, label %async.{id}.complete, label %async.{id}.cancel"
            ));
            self.start_block(format!("async.{id}.cancel"));
            if self.events {
                let frame = self.pool_storage().ok_or("missing subscription")?;
                self.emit_line(format!("  call i64 @nx_async_cmd(ptr %nx.events, i32 34, i64 0, i64 0, i64 0, ptr {frame},ptr null)"));
            }
            self.emit_line(format!("  br label %async.{id}.exit"));
            return Ok((String::new(), ValType::Void));
        }
        if op == "#resume:pool" {
            self.pool_start(args)?;
            return Ok((String::new(), ValType::Void));
        }
        if let ("#resume:input", [Expr::Int(id)]) = (op, args) {
            let value = self.fresh_tmp();
            self.emit_line(format!("  {value} = load i64, ptr %async.{id}.arg"));
            return Ok((value, ValType::Int));
        }
        if let ("#resume:cancel", [Expr::String(key)]) = (op, args) {
            if self.events
                && self
                    .entry_allocas
                    .iter()
                    .any(|s| s.starts_with(&format!("  %rx.{key} = ")))
            {
                self.emit_line(format!("  call i64 @nx_async_cmd(ptr %nx.events, i32 34, i64 0, i64 0, i64 0, ptr %rx.{key},ptr null)"));
            }
            return Ok((String::new(), ValType::Void));
        }
        if op == "#resume:dynamic" {
            self.dynamic_start(args)?;
            return Ok((String::new(), ValType::Void));
        }
        if let ("#resume:lane", [Expr::Int(id)]) = (op, args) {
            return Ok((format!("%async.{id}.index"), ValType::Int));
        }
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
            "#resume:group" | "#resume:batch" | "#resume:nested" => {
                let batch = op == "#resume:batch";
                // A runnable lane occurs exactly once. Encode its continuation
                // in the queue item as pc * width + lane. Initial pc is zero.
                if !batch && ids[2] != 0 {
                    self.entry_allocas
                        .push(format!("  %{g}.waiting = alloca i32, align 4"));
                    self.emit_line(format!("  store i32 -1, ptr %{g}.waiting"));
                }
                let states = if batch { (ids[2] + 1) * task } else { 0 };
                if states > i64::from(u32::MAX) {
                    return Err("Task の中断位置が多すぎます".into());
                }
                let small = batch && states <= 256;
                let item = if small { "i8" } else { "i32" };
                if self.group.is_some() != (op == "#resume:nested") {
                    return Err("中断グループの階層が一致しません".into());
                }
                let parent = self.group.take();
                self.group = Some(Box::new(Group {
                    width: task.to_string(),
                    event_group: (*group, !batch && ids[2] != 0),
                    parent,
                    dynamic: None,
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
                if let [_, _, _, outer, lane, pc] = ids.as_slice() {
                    self.emit_line(format!("  store i32 {pc}, ptr %async.{outer}.{lane}.pc"));
                    self.emit_line(format!("  br label %async.{outer}.push"));
                    self.start_block(format!("async.{outer}.{lane}.resume.{pc}"));
                }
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
                let target = if std::mem::take(&mut self.park_next) {
                    if self.pool_storage().is_some() {
                        "park"
                    } else {
                        "poll"
                    }
                } else {
                    "push"
                };
                self.emit_line(format!("  br label %{g}.{target}"));
                self.start_block(format!("{t}.resume.{}", ids[2]));
                self.check_winner();
            }
            "#resume:wait" => {
                let pc = ids[2];
                let target = ids[3];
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
            "#resume:done" | "#resume:notify" => {
                // Only an individually awaited child has a reader for its
                // completed state. Task.all needs just the remaining count.
                if op == "#resume:notify" {
                    self.emit_line(format!("  store i32 -1, ptr %{t}.pc"));
                    let parent = ids[2];
                    let width = parent + 1;
                    self.emit_line(format!("  %{t}.waiting = load i32, ptr %{g}.waiting"));
                    self.emit_line(format!("  %{t}.match = icmp eq i32 %{t}.waiting, {task}"));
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
            "#resume:complete" => {
                self.emit_line(format!("  %{g}.left = sub i64 %{g}.remaining, 1"));
                self.emit_line(format!("  store i64 %{g}.left, ptr %{g}.live"));
                self.emit_line(format!("  br label %{g}.poll"));
            }
            "#resume:join" => {
                let dynamic = self.group.as_ref().is_some_and(|p| p.dynamic.is_some())
                    && self.pool_storage().is_none();
                self.finish_group()?;
                self.start_block(format!("{g}.exit"));
                if dynamic {
                    self.emit_line(format!("  call void @free(ptr %{g}.storage)"));
                    self.emit_line(format!("  br label %{g}.end"));
                    self.start_block(format!("{g}.end"));
                }
            }
            _ => return Err("invalid resume operation".into()),
        }
        Ok((String::new(), ValType::Void))
    }
}

impl FnEmit<'_> {
    // One allocation holds the queue followed by per-child records. The
    // first word of each record is the pc. Remaining words are live scalars.
    fn dynamic_start(&mut self, args: &[Expr]) -> Result<(), String> {
        let [Expr::Int(id), length, names @ ..] = args else {
            return Err("invalid dynamic group".into());
        };
        if self.group.is_some() {
            return Err("入れ子の可変長グループには対応していません".into());
        }
        let (n, ty) = self.emit_expr(length)?;
        if ty != ValType::Int {
            return Err("Task の件数は int が必要です".into());
        }
        let g = format!("async.{id}");
        let stride = names.len() + 1;
        let bytes = (stride + 1) * 8;
        self.emit_line(format!("  %{g}.empty = icmp eq i64 {n}, 0"));
        self.emit_line(format!(
            "  br i1 %{g}.empty, label %{g}.end, label %{g}.alloc"
        ));
        self.start_block(format!("{g}.alloc"));
        self.emit_line(format!(
            "  %{g}.fits = icmp ule i64 {n}, {}",
            i64::MAX / (bytes as i64)
        ));
        self.allocation_result(format!("%{g}.fits"))?;
        self.emit_line(format!("  %{g}.size = mul i64 {n}, {bytes}"));
        self.emit_line(format!("  %{g}.storage = call ptr @malloc(i64 %{g}.size)"));
        self.require_allocation(&format!("%{g}.storage"))?;
        self.emit_line(format!(
            "  %{g}.records = getelementptr i64, ptr %{g}.storage, i64 {n}"
        ));
        for (name, v) in [
            ("live", n.as_str()),
            ("head", "0"),
            ("tail", "0"),
            ("next", "0"),
        ] {
            self.entry_allocas
                .push(format!("  %{g}.{name} = alloca i64, align 8"));
            self.emit_line(format!("  store i64 {v}, ptr %{g}.{name}"));
        }
        self.emit_line(format!("  br label %{g}.init"));
        self.start_block(format!("{g}.init"));
        self.emit_line(format!("  %{g}.i = load i64, ptr %{g}.next"));
        self.emit_line(format!(
            "  %{g}.dest = getelementptr i64, ptr %{g}.storage, i64 %{g}.i"
        ));
        self.emit_line(format!("  store i64 %{g}.i, ptr %{g}.dest"));
        self.emit_line(format!("  %{g}.offset = mul i64 %{g}.i, {stride}"));
        self.emit_line(format!(
            "  %{g}.initial = getelementptr i64, ptr %{g}.records, i64 %{g}.offset"
        ));
        self.emit_line(format!("  store i32 0, ptr %{g}.initial"));
        self.emit_line(format!("  %{g}.inc = add i64 %{g}.i, 1"));
        self.emit_line(format!("  store i64 %{g}.inc, ptr %{g}.next"));
        self.emit_line(format!("  %{g}.more = icmp ult i64 %{g}.inc, {n}"));
        self.emit_line(format!(
            "  br i1 %{g}.more, label %{g}.init, label %{g}.poll"
        ));
        let prelude = self.cur_block;
        self.start_block(format!("{g}.poll"));
        self.emit_line(format!("  %{g}.remaining = load i64, ptr %{g}.live"));
        self.emit_line(format!("  %{g}.done = icmp eq i64 %{g}.remaining, 0"));
        self.emit_line(format!(
            "  br i1 %{g}.done, label %{g}.exit, label %{g}.pop"
        ));
        self.start_block(format!("{g}.pop"));
        self.emit_line(format!("  %{g}.h = load i64, ptr %{g}.head"));
        self.emit_line(format!(
            "  %{g}.q = getelementptr i64, ptr %{g}.storage, i64 %{g}.h"
        ));
        self.emit_line(format!("  %{g}.index = load i64, ptr %{g}.q"));
        self.advance(&g, "head", "h", &n);
        self.emit_line(format!("  %{g}.row = mul i64 %{g}.index, {stride}"));
        self.emit_line(format!(
            "  %{g}.0.pc = getelementptr i64, ptr %{g}.records, i64 %{g}.row"
        ));
        let mut slots = std::collections::HashMap::new();
        for (i, name) in names.iter().enumerate() {
            let Expr::String(name) = name else {
                return Err("invalid frame slot".into());
            };
            let ptr = format!("%{g}.slot.{i}");
            self.emit_line(format!(
                "  {ptr} = getelementptr i64, ptr %{g}.0.pc, i64 {}",
                i + 1
            ));
            slots.insert(name.clone(), ptr);
        }
        self.emit_line(format!("  br label %{g}.0.poll"));
        self.start_block(format!("{g}.push"));
        self.emit_line(format!("  %{g}.back = load i64, ptr %{g}.tail"));
        self.emit_line(format!(
            "  %{g}.tailptr = getelementptr i64, ptr %{g}.storage, i64 %{g}.back"
        ));
        self.emit_line(format!("  store i64 %{g}.index, ptr %{g}.tailptr"));
        self.advance(&g, "tail", "back", &n);
        self.emit_line(format!("  br label %{g}.poll"));
        self.group = Some(Box::new(Group {
            width: n.clone(),
            event_group: (*id, false),
            parent: None,
            dynamic: Some(Dynamic {
                storage: format!("%{g}.storage"),
                slots,
            }),
            batch: None,
            prelude,
            first: self.local_mark(),
            failures: vec![],
        }));
        Ok(())
    }
    fn advance(&mut self, g: &str, slot: &str, old: &str, n: &str) {
        self.emit_line(format!("  %{g}.{slot}.inc = add i64 %{g}.{old}, 1"));
        self.emit_line(format!(
            "  %{g}.{slot}.wrap = icmp eq i64 %{g}.{slot}.inc, {n}"
        ));
        self.emit_line(format!(
            "  %{g}.{slot}.next = select i1 %{g}.{slot}.wrap, i64 0, i64 %{g}.{slot}.inc"
        ));
        self.emit_line(format!("  store i64 %{g}.{slot}.next, ptr %{g}.{slot}"));
    }
}

impl FnEmit<'_> {
    // Each call site has its own CFG but shares a frame with the other
    // publishers and the join point of this lexical subscription.
    fn pool_start(&mut self, args: &[Expr]) -> Result<(), String> {
        let [
            Expr::Int(id),
            Expr::Int(width),
            Expr::String(key),
            Expr::Int(mode),
            input,
            initialized,
            Expr::Bool(events),
            names @ ..,
        ] = args
        else {
            return Err("invalid subscription frame".into());
        };
        if self.group.is_some() {
            return Err("並行購読を別のタスクグループ内では実行できません".into());
        }
        let stride = names.len() + 2;
        let size = 5 + (*width as usize) * (stride + 1);
        if size > 32768 {
            return Err("並行購読の保存領域が 256 KiB を超えました".into());
        }
        let frame = format!("%rx.{key}");
        let alloc = format!("  {frame} = alloca [{size} x i64], align 8");
        if let Some(old) = self
            .entry_allocas
            .iter()
            .find(|s| s.starts_with(&format!("  {frame} = ")))
        {
            if old != &alloc {
                return Err("購読の再開位置が一致しません".into());
            }
        } else {
            self.entry_allocas.push(alloc);
        }
        let wake = if *events { "@nx_async_wake" } else { "null" };
        let g = format!("async.{id}");
        let (value, ty) = self.emit_expr(input)?;
        if ty != ValType::Int {
            return Err("mergeMap の引数には int が必要です".into());
        }
        let init = self.emit_expr(initialized)?.0;
        self.emit_line(format!("  %{g}.new = icmp eq i64 {init}, 0"));
        self.emit_line(format!(
            "  br i1 %{g}.new, label %{g}.reset, label %{g}.init"
        ));
        self.start_block(format!("{g}.reset"));
        if *events {
            if !self.events {
                self.events = true;
                self.entry_allocas.push("  %nx.events = alloca i8".into());
            }
            self.emit_line(format!("  call i64 @nx_async_cmd(ptr %nx.events, i32 34, i64 0, i64 0, i64 0, ptr {frame},ptr null)"));
        }
        self.emit_line(format!(
            "  call void @nx_rx_reset(ptr {frame},i64 {width},i64 {stride})"
        ));
        self.emit_line(format!("  br label %{g}.init"));
        self.start_block(format!("{g}.init"));
        let prelude = self.cur_block;
        for (label, op, lane, arg) in [
            ("init", *mode, "0".to_owned(), value),
            ("push", 3, format!("%{g}.index"), "0".into()),
            ("complete", 4, format!("%{g}.index"), "0".into()),
            ("park", 5, format!("%{g}.index"), "0".into()),
        ] {
            if label != "init" {
                self.start_block(format!("{g}.{label}"));
            }
            self.emit_line(format!("  %{g}.{label}.next = call i64 @nx_rx_step(ptr {frame},i64 {width},i64 {stride},i32 {op},i64 {lane},i64 {arg},ptr {wake})"));
            self.emit_line(format!("  br label %{g}.poll"));
        }
        self.start_block(format!("{g}.poll"));
        let phi = ["init", "push", "complete", "park"]
            .map(|l| format!("[ %{g}.{l}.next, %{g}.{l} ]"))
            .join(", ");
        self.emit_line(format!("  %{g}.index = phi i64 {phi}"));
        self.emit_line(format!("  %{g}.done = icmp slt i64 %{g}.index, 0"));
        self.emit_line(format!(
            "  br i1 %{g}.done, label %{g}.exit, label %{g}.pop"
        ));
        self.start_block(format!("{g}.pop"));
        self.emit_line(format!(
            "  %{g}.records = getelementptr i64, ptr {frame}, i64 {}",
            width + 5
        ));
        self.emit_line(format!("  %{g}.row = mul i64 %{g}.index, {stride}"));
        self.emit_line(format!(
            "  %{g}.0.pc = getelementptr i64, ptr %{g}.records, i64 %{g}.row"
        ));
        self.emit_line(format!(
            "  %{g}.arg = getelementptr i64, ptr %{g}.0.pc, i64 1"
        ));
        let mut slots = std::collections::HashMap::new();
        for (i, n) in names.iter().enumerate() {
            let Expr::String(name) = n else {
                return Err("invalid slot".into());
            };
            let ptr = format!("%{g}.slot.{i}");
            self.emit_line(format!(
                "  {ptr} = getelementptr i64, ptr %{g}.0.pc, i64 {}",
                i + 2
            ));
            slots.insert(name.clone(), ptr);
        }
        self.emit_line(format!("  br label %{g}.0.poll"));
        self.group = Some(Box::new(Group {
            width: width.to_string(),
            event_group: (*id, false),
            parent: None,
            batch: None,
            dynamic: Some(Dynamic {
                storage: frame,
                slots,
            }),
            prelude,
            first: self.local_mark(),
            failures: vec![],
        }));
        Ok(())
    }
    pub(super) fn pool_storage(&self) -> Option<String> {
        self.group
            .as_ref()?
            .dynamic
            .as_ref()
            .filter(|d| d.storage.starts_with("%rx."))
            .map(|d| d.storage.clone())
    }
}
