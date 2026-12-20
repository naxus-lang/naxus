mod build;
mod check;
mod compile;
mod graph;
mod layout;
mod new;
mod repl;
mod run;
mod test;

use crate::{
    driver::{self, Timings},
    native, project,
};
use std::{path::Path, process::ExitCode};

pub(super) fn dispatch(args: &[String], timing: &mut Timings) -> Result<ExitCode, String> {
    let rest = &args[1..];
    match args[0].as_str() {
        "--version" | "-V" if rest.is_empty() => println!("naxus {}", env!("CARGO_PKG_VERSION")),
        "doctor" if rest.is_empty() => native::doctor()?,
        "new" => new::run(rest)?,
        "clean" if rest.is_empty() => driver::clean(&project::discover()?)?,
        "check" => check::run(rest, timing)?,
        "compile" => compile::run(rest, timing)?,
        "graph" => graph::run(rest)?,
        "layout" => layout::run(rest, timing)?,
        "repl" => repl::run(),
        "test" | "spec" => return test::run(&project::discover()?, args, timing),
        "build" => return build::execute(args, timing),
        "run" => {
            let (bin, rest) = build::prepare(args, timing)?;
            return run::execute(bin, rest);
        }
        "doctor" | "clean" | "--version" | "-V" => {
            return Err("引数が不正です。naxus --help".into());
        }
        file if file.ends_with(".nx") => compile::default_file(Path::new(file), timing)?,
        _ => return Err("未知のコマンドです。`naxus --help`".into()),
    }
    Ok(ExitCode::SUCCESS)
}
