//! Target-specific settings shared by the driver and LLVM emission.
#[derive(Default, Clone, Copy, PartialEq)]
pub enum Entry {
    #[default]
    Main,
    Host,
    Bare,
}
#[derive(Default, Clone, Copy)]
pub struct Output {
    pub entry: Entry,
    pub no_runtime: bool,
    pub no_extern: bool,
    pub clock_driver: bool,
}
impl Output {
    pub(super) fn runtime_disabled(self) -> bool {
        self.no_runtime || self.entry == Entry::Bare
    }
    pub fn key(self) -> u8 {
        self.entry as u8
            | (self.runtime_disabled() as u8) << 2
            | (self.no_extern as u8) << 3
            | (self.clock_driver as u8) << 4
    }
    pub fn stack(self) -> bool {
        self.no_extern || self.entry == Entry::Bare
    }
    pub(super) fn host(self) -> bool {
        self.entry != Entry::Main
    }
}
