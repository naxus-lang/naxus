//! Dynamic groups allocate per-child records. Reactive pools share a frame
//! across publishers and the join point of a subscription.
use super::{Dynamic, Group};
use crate::*;

impl FunctionEmitter<'_> {
    // One allocation holds the queue followed by per-child records. The
    // first word of each record is the pc. Remaining words are live scalars.
    pub(super) fn dynamic_start(&mut self, args: &[Expr]) -> Result<(), String> {
        let [Expr::Int(id), length, names @ ..] = args else {
            return Err("invalid dynamic group".into());
        };
        if self.flow.group.is_some() {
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
            self.body
                .alloca(format!("  %{g}.{name} = alloca i64, align 8"));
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
        let prelude = self.body.current();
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
        self.flow.group = Some(Box::new(Group {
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

impl FunctionEmitter<'_> {
    // Each call site has its own CFG but shares a frame with the other
    // publishers and the join point of this lexical subscription.
    pub(super) fn pool_start(&mut self, args: &[Expr]) -> Result<(), String> {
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
        if self.flow.group.is_some() {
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
            .body
            .allocas()
            .iter()
            .find(|s| s.starts_with(&format!("  {frame} = ")))
        {
            if old != &alloc {
                return Err("購読の再開位置が一致しません".into());
            }
        } else {
            self.body.alloca(alloc);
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
            if !self.flow.events {
                self.flow.events = true;
                self.body.alloca("  %nx.events = alloca i8".into());
            }
            self.emit_line(format!("  call i64 @nx_async_cmd(ptr %nx.events, i32 34, i64 0, i64 0, i64 0, ptr {frame},ptr null)"));
        }
        self.emit_line(format!(
            "  call void @nx_rx_reset(ptr {frame},i64 {width},i64 {stride})"
        ));
        self.emit_line(format!("  br label %{g}.init"));
        self.start_block(format!("{g}.init"));
        let prelude = self.body.current();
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
        self.flow.group = Some(Box::new(Group {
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
    pub(crate) fn pool_storage(&self) -> Option<String> {
        self.flow
            .group
            .as_ref()?
            .dynamic
            .as_ref()
            .filter(|d| d.storage.starts_with("%rx."))
            .map(|d| d.storage.clone())
    }
}
