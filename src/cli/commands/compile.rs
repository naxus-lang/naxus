use crate::{
    codegen::{DiStorage, Entry, Output, Partition},
    driver::{CompileOptions, InputMode, Timings, compile_to_ll},
};
use naxus_syntax::load::MAX_PARSE_JOBS;
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
};

fn default_output(input: &Path) -> PathBuf {
    PathBuf::from("out").join(input.with_extension("ll"))
}

pub(super) fn default_file(input: &Path, timing: &mut Timings) -> Result<(), String> {
    compile(
        input,
        default_output(input),
        CompileOptions::default(),
        timing,
    )
}

pub(super) fn run(args: &[String], timing: &mut Timings) -> Result<(), String> {
    let (file, flags) = args.split_first().ok_or("入力 .nx を指定してください")?;
    let input = Path::new(file);
    let (output, options) = parse(flags)?;
    compile(
        input,
        output.unwrap_or_else(|| default_output(input)),
        options,
        timing,
    )
}

fn compile(
    input: &Path,
    output: PathBuf,
    options: CompileOptions,
    timing: &mut Timings,
) -> Result<(), String> {
    compile_to_ll(input, &output, options, timing)?;
    eprintln!("wrote {}", output.display());
    Ok(())
}

fn parse(flags: &[String]) -> Result<(Option<PathBuf>, CompileOptions), String> {
    let mut args = flags.iter().map(String::as_str);
    let mut seen = HashSet::new();
    let mut path = None;
    let mut entry = Entry::Main;
    let (mut none, mut strict, mut clock, mut stack) = (false, false, false, false);
    let mut units = 1;
    let mut partition = None;
    let mut input = InputMode::Serial;
    while let Some(flag) = args.next() {
        if !seen.insert(if flag == "--output" { "-o" } else { flag }) {
            return Err(format!("オプションが重複しています: {flag}"));
        }
        let missing = || format!("{flag} に値が必要です");
        match flag {
            "-o" | "--output" => {
                let output = args.next().ok_or_else(missing)?;
                path = Some(PathBuf::from(output));
            }
            "--entry" => {
                entry = match args.next() {
                    Some("host") => Entry::Host,
                    Some("main") => Entry::Main,
                    Some("baremetal") => Entry::Bare,
                    _ => return Err("--entry main|host|baremetal".into()),
                }
            }
            "--runtime" => {
                none = match args.next() {
                    Some("none") => true,
                    Some("auto") => false,
                    _ => return Err("--runtime auto|none".into()),
                }
            }
            "--no-extern" => strict = true,
            "--async-driver" if args.next() == Some("clock") => clock = true,
            "--di-stack" => stack = true,
            "--incremental" => {
                if matches!(input, InputMode::Parallel(_)) {
                    return Err("--incremental と --parse-jobs は併用できません".into());
                }
                input = InputMode::Incremental;
            }
            "--parse-jobs" => {
                let jobs = args
                    .next()
                    .ok_or_else(missing)?
                    .parse::<usize>()
                    .ok()
                    .filter(|n| (1..=MAX_PARSE_JOBS).contains(n))
                    .ok_or_else(|| {
                        format!("--parse-jobs には 1〜{MAX_PARSE_JOBS} を指定してください")
                    })?;
                if matches!(input, InputMode::Incremental) {
                    return Err("--incremental と --parse-jobs は併用できません".into());
                }
                input = InputMode::Parallel(jobs);
            }
            "--emit-units" => {
                units = args
                    .next()
                    .ok_or_else(missing)?
                    .parse::<usize>()
                    .ok()
                    .filter(|n| (2..=64).contains(n))
                    .ok_or("--emit-units には 2〜64 を指定してください")?
            }
            "--partition" => {
                partition = Some(match args.next().ok_or_else(missing)? {
                    "hash" => Partition::Hash,
                    "di" => Partition::Di,
                    "calls" => Partition::Calls,
                    _ => {
                        return Err("--partition hash|di|calls には --emit-units が必要です".into());
                    }
                })
            }
            _ => return Err(format!("不明なオプション: {flag}")),
        }
    }
    if clock && (strict || entry == Entry::Main) {
        return Err(
            "--async-driver clock は外部時計を提供する host / baremetal で使ってください".into(),
        );
    }
    if units > 1 {
        if matches!(input, InputMode::Incremental) {
            return Err("--emit-units と --incremental は併用できません".into());
        }
        if path
            .as_ref()
            .is_none_or(|p| p.to_string_lossy().starts_with('-'))
        {
            return Err("--emit-units には -o で出力ディレクトリを指定してください".into());
        }
    } else if partition.is_some() {
        return Err("--partition hash|di|calls には --emit-units が必要です".into());
    }
    let mode = Output {
        entry,
        no_runtime: none,
        no_extern: strict,
        clock_driver: clock,
    };
    let storage = if stack || mode.stack() {
        DiStorage::Stack
    } else {
        DiStorage::Arena
    };
    Ok((
        path,
        CompileOptions {
            input,
            units,
            mode,
            storage,
            partition: partition.unwrap_or_default(),
        },
    ))
}

#[cfg(test)]
#[path = "compile.test.rs"]
mod tests;
