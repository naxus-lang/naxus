//! Compiler orchestration. No argument parsing or process exit policy.
mod artifact;
mod build;
mod compile;
mod incremental;
mod input;
mod options;
mod replace;
mod timings;

pub(crate) use build::{build, build_test, clean};
pub(crate) use compile::{compile_to_ll, emit_program};
pub(crate) use input::analyze;
pub(crate) use options::{CompileOptions, InputMode};
pub(crate) use timings::Timings;
