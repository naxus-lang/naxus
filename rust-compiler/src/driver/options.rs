use crate::codegen::{DiStorage, Output, Partition};

#[derive(Default, Clone, Copy)]
pub(crate) enum InputMode {
    #[default]
    Serial,
    Parallel(usize),
    Incremental,
}

#[derive(Clone, Copy)]
pub(crate) struct CompileOptions {
    pub input: InputMode,
    pub storage: DiStorage,
    pub units: usize,
    pub partition: Partition,
    pub mode: Output,
}

impl Default for CompileOptions {
    fn default() -> Self {
        Self {
            input: InputMode::Serial,
            storage: DiStorage::Arena,
            units: 1,
            partition: Partition::Hash,
            mode: Output::default(),
        }
    }
}
