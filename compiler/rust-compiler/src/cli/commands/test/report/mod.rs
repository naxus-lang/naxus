mod json;
mod junit;
use super::options::Options;
use naxus_syntax::testing::Case;
use std::{
    env,
    io::{self, IsTerminal, Write},
    path::PathBuf,
    process::ExitCode,
};

pub(super) struct Report {
    pub(super) file: PathBuf,
    pub(super) case: Case,
    pub(super) failure: Option<String>,
}
impl Report {
    fn state(&self, list: bool) -> &'static str {
        if self.case.skip {
            "skipped"
        } else if list {
            "listed"
        } else if self.failure.is_some() {
            "failed"
        } else {
            "passed"
        }
    }
    pub(super) fn name(&self) -> String {
        format!(
            "{}:{} {} — {}",
            self.file.display(),
            self.case.line,
            self.case.method,
            self.case.label
        )
    }
}

pub(super) fn colors(stream: impl IsTerminal) -> bool {
    stream.is_terminal()
        && env::var_os("NO_COLOR").is_none_or(|s| s.is_empty())
        && env::var("TERM").as_deref() != Ok("dumb")
}
pub(super) fn paint(s: &str, code: u8, color: bool) -> String {
    if color {
        format!("\x1b[{code}m{s}\x1b[0m")
    } else {
        s.to_owned()
    }
}
fn suites(records: &[Report]) {
    let color = colors(io::stdout());
    for group in records.chunk_by(|a, b| a.file == b.file) {
        let (state, code) = if group.iter().any(|r| r.failure.is_some()) {
            ("FAIL", 31)
        } else if group.iter().all(|r| r.case.skip) {
            ("SKIP", 33)
        } else {
            ("PASS", 32)
        };
        println!(
            " {}  {}",
            paint(state, code, color),
            group[0].file.display()
        );
        for r in group {
            let (mark, code) = if r.case.skip {
                ("–", 33)
            } else if r.failure.is_some() {
                ("×", 31)
            } else {
                ("✓", 32)
            };
            let label = if r.case.label.is_empty() {
                &r.case.method
            } else {
                &r.case.label
            };
            let suffix = if r.case.skip { " (skipped)" } else { "" };
            println!("   {} {label}{suffix}", paint(mark, code, color));
            if let Some(message) = &r.failure {
                println!(
                    "     {}:{} {}",
                    r.file.display(),
                    r.case.line,
                    r.case.method
                );
                for line in message.lines() {
                    println!("     {line}")
                }
            }
        }
    }
}

pub(super) fn render(records: &[Report], opts: &Options, coverage: Option<String>) -> ExitCode {
    let failed = records.iter().filter(|r| r.failure.is_some()).count();
    let skipped = records.iter().filter(|r| r.case.skip).count();
    let count = records.len();
    if opts.json {
        json::render(records, opts.list)
    } else if opts.junit {
        junit::render(records, failed, skipped)
    } else if opts.list {
        for r in records {
            println!("{} {}", r.state(true), r.name());
        }
    } else {
        suites(records)
    }
    if let Some(table) = coverage {
        let _ = io::stdout().flush();
        eprint!("{table}");
    }
    if !opts.json && !opts.junit && !opts.list {
        println!(
            "\n Tests  {} passed, {failed} failed, {skipped} skipped ({count})",
            count - failed - skipped
        );
    }
    if failed == 0 {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
