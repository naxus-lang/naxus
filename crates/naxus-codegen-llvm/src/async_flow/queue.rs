//! A bounded FIFO per lexical group. The current item stays at the head
//! until it yields (move to tail) or completes (remove). Every suspension
//! has a statically known target, so no function pointer escapes the frame.
use super::Group;
use crate::FunctionEmitter;
use naxus_syntax::resume::Resume;

impl FunctionEmitter<'_> {
    pub(super) fn start_queue(
        &mut self,
        group: usize,
        width: usize,
        operation: Resume,
    ) -> Result<(), String> {
        let g = format!("async.{group}");
        let batch = matches!(operation, Resume::Batch { .. });
        let spawned = matches!(
            operation,
            Resume::Group { spawned: 1, .. } | Resume::Nested { spawned: 1, .. }
        );
        // A runnable lane occurs exactly once. Encode its continuation
        // in the queue item as pc * width + lane. Initial pc is zero.
        if spawned {
            self.body
                .alloca(format!("  %{g}.waiting = alloca i32, align 4"));
            self.emit_line(format!("  store i32 -1, ptr %{g}.waiting"));
        }
        let states = if let Resume::Batch { checkpoints, .. } = operation {
            (checkpoints as u64 + 1) * width as u64
        } else {
            0
        };
        if states > u64::from(u32::MAX) {
            return Err("Task の中断位置が多すぎます".into());
        }
        let small = batch && states <= 256;
        let item = if small { "i8" } else { "i32" };
        let parent = self.flow.group.take();
        self.flow.group = Some(Box::new(Group {
            width: width.to_string(),
            event_group: (group as i64, spawned),
            parent,
            dynamic: None,
            batch: None,
            prelude: self.body.current(),
            first: self.local_mark(),
            failures: vec![],
        }));
        self.body
            .alloca(format!("  %{g}.queue = alloca [{width} x {item}], align 4"));
        if batch {
            self.body
                .alloca(format!("  %{g}.0.pc = alloca i32, align 4"));
        }
        for i in 0..width {
            if !batch {
                self.body
                    .alloca(format!("  %{g}.{i}.pc = alloca i32, align 4"));
                self.emit_line(format!("  store i32 0, ptr %{g}.{i}.pc"));
            }
            self.emit_line(format!(
                "  %{g}.slot.{i} = getelementptr {item}, ptr %{g}.queue, i32 {i}"
            ));
            self.emit_line(format!("  store {item} {i}, ptr %{g}.slot.{i}"));
        }
        for (n, v) in [("head", 0), ("tail", 0), ("live", width)] {
            self.body
                .alloca(format!("  %{g}.{n} = alloca i32, align 4"));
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
            self.emit_line(format!("  %{g}.id = urem i32 %{g}.item, {width}"));
            self.emit_line(format!("  %{g}.pc = udiv i32 %{g}.item, {width}"));
            self.emit_line(format!("  store i32 %{g}.pc, ptr %{g}.0.pc"));
        } else {
            self.emit_line(format!("  %{g}.id = load i32, ptr %{g}.p"));
        }
        self.emit_line(format!("  %{g}.inc = add i32 %{g}.h, 1"));
        self.emit_line(format!("  %{g}.next = urem i32 %{g}.inc, {width}"));
        self.emit_line(format!("  store i32 %{g}.next, ptr %{g}.head"));
        if batch {
            self.flow.group.as_mut().unwrap().batch =
                Some((group as i64, width as i64, self.body.current()));
            self.emit_line(format!("  %{g}.index = zext i32 %{g}.id to i64"));
            self.emit_line(format!("  br label %{g}.0.poll"));
        } else {
            let cases = (0..width)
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
            self.emit_line(format!("  %{g}.offset = mul i32 %{g}.resume, {width}"));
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
        self.emit_line(format!("  %{g}.end = urem i32 %{g}.plus, {width}"));
        self.emit_line(format!("  store i32 %{g}.end, ptr %{g}.tail"));
        if let Resume::Nested {
            outer, lane, pc, ..
        } = operation
        {
            self.emit_line(format!("  store i32 {pc}, ptr %async.{outer}.{lane}.pc"));
            self.emit_line(format!("  br label %async.{outer}.push"));
            self.start_block(format!("async.{outer}.{lane}.resume.{pc}"));
        }
        self.emit_line(format!("  br label %{g}.poll"));
        Ok(())
    }
}
