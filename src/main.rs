//! Naxus executable. Command handling lives in cli, compilation in driver.
use naxus_codegen_llvm as codegen;

mod cli;
mod driver;
mod native;
mod project;

fn main() -> std::process::ExitCode {
    cli::run(std::env::args().skip(1).collect())
}
