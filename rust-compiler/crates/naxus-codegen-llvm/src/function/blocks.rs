//! Block order and SSA names belong to one function. The entry block owns
//! the allocations even when a later branch or an async resume needs them.
struct EmittedBlock {
    label: String,
    insts: Vec<String>,
}

pub(crate) struct Body {
    entry_allocas: Vec<String>,
    blocks: Vec<EmittedBlock>,
    cur_block: usize,
    tmp: usize,
    label_id: usize,
}

impl Body {
    pub(super) fn new() -> Self {
        Self {
            entry_allocas: vec![],
            blocks: vec![EmittedBlock {
                label: "method.entry".into(),
                insts: vec![],
            }],
            cur_block: 0,
            tmp: 0,
            label_id: 0,
        }
    }

    pub(crate) fn current(&self) -> usize {
        self.cur_block
    }
    pub(crate) fn select(&mut self, index: usize) {
        self.cur_block = index
    }
    pub(crate) fn next_tmp(&self) -> usize {
        self.tmp
    }
    pub(crate) fn offset(&self) -> usize {
        self.blocks[self.cur_block].insts.len()
    }
    pub(crate) fn label(&self) -> &str {
        &self.blocks[self.cur_block].label
    }
    pub(crate) fn alloca(&mut self, inst: String) {
        self.entry_allocas.push(inst)
    }
    pub(crate) fn allocas(&self) -> &[String] {
        &self.entry_allocas
    }
    pub(crate) fn instructions(&mut self, index: usize) -> &mut Vec<String> {
        &mut self.blocks[index].insts
    }
    pub(crate) fn named_instructions(&mut self, name: &str) -> Option<&mut Vec<String>> {
        self.blocks
            .iter_mut()
            .find(|b| b.label == name)
            .map(|b| &mut b.insts)
    }
    pub(super) fn fresh_tmp(&mut self) -> String {
        let n = self.tmp;
        self.tmp += 1;
        format!("%tmp.{n}")
    }

    pub(super) fn fresh_label(&mut self, prefix: &str) -> String {
        let n = self.label_id;
        self.label_id += 1;
        format!("{prefix}.{n}")
    }

    pub(super) fn emit_line(&mut self, line: String) {
        self.blocks[self.cur_block].insts.push(line);
    }

    pub(super) fn start_block(&mut self, label: String) {
        self.blocks.push(EmittedBlock {
            label,
            insts: Vec::new(),
        });
        self.cur_block = self.blocks.len() - 1;
    }

    pub(super) fn render(&self, events: bool) -> String {
        let mut out = String::new();
        for (i, block) in self.blocks.iter().enumerate() {
            if i > 0 {
                out.push('\n');
            }
            out.push_str(&format!("{}:\n", block.label));
            if i == 0 {
                for a in &self.entry_allocas {
                    out.push_str(a);
                    out.push('\n');
                }
            }
            for inst in &block.insts {
                if events && inst.trim_start().starts_with("ret ") {
                    out.push_str("  call i64 @nx_async_cmd(ptr %nx.events, i32 99, i64 0, i64 0, i64 0, ptr null, ptr null)\n");
                }
                out.push_str(inst);
                out.push('\n');
            }
        }
        out
    }
}

#[cfg(test)]
#[path = "blocks.test.rs"]
mod tests;
