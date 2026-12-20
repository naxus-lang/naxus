mod args;
mod commands;
mod diagnostic;

use crate::driver::Timings;
use std::process::ExitCode;

pub(crate) fn run(mut args: Vec<String>) -> ExitCode {
    let mut timing = Timings::default();
    timing.enabled = args::take_timings(&mut args);
    if args.is_empty()
        || args
            .iter()
            .take_while(|a| a.as_str() != "--")
            .any(|a| a == "-h" || a == "--help")
    {
        args::print_usage();
        return ExitCode::SUCCESS;
    }
    commands::dispatch(&args, &mut timing).unwrap_or_else(diagnostic::report)
}
