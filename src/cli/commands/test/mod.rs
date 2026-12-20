//! Test command orchestration. Discovery and listing never build applications.
mod coverage;
mod discover;
mod execute;
mod options;
mod report;
mod workspace;

use crate::driver::{self, Timings};
use naxus_syntax::{manifest::Project, testing::Suite};
use options::Options;
use report::{Report, colors};
use std::{io, path::Path, process::ExitCode};

type Result<T> = std::result::Result<T, String>;
fn err(e: io::Error) -> String {
    e.to_string()
}

fn select(suite: &Suite, path: &Path, opts: &Options) -> Vec<(usize, Report)> {
    let mut selected = Vec::new();
    for (id, case) in suite.cases.iter().enumerate() {
        let result = Report {
            file: path.to_path_buf(),
            case: case.clone(),
            failure: None,
        };
        if opts
            .filter
            .as_ref()
            .is_some_and(|filter| !result.name().contains(filter))
        {
            continue;
        }
        selected.push((id, result));
    }
    selected
}

pub(super) fn run(p: &Project, args: &[String], timing: &mut Timings) -> Result<ExitCode> {
    let opts = Options::parse(args)?;
    let mut records = Vec::new();
    let mut app = None;
    let files = discover::files()?;
    let tmp = if opts.list {
        None
    } else {
        Some(workspace::Temp::create()?)
    };
    let mut coverage = coverage::Coverage::default();
    if opts.coverage && !opts.list {
        coverage.index(&p.root.join("src"))?
    }
    for path in files {
        let spec = discover::is_spec(&path)?;
        if !opts.all && spec != opts.spec {
            continue;
        }
        let suite = Suite::read(p, &path)?;
        let mut selected = select(&suite, &path, &opts);
        if let Some(tmp) = &tmp
            && selected.iter().any(|(_, r)| !r.case.skip)
        {
            let mut program = suite.program()?;
            if opts.coverage && !spec {
                coverage.instrument(&suite, &mut program)
            }
            let exe = driver::build_test(program, p, opts.release, &tmp.0, |w| eprintln!("{w}"))?;
            if spec && app.is_none() {
                p.main()?;
                app = Some(driver::build(p, opts.release, &[], timing)?);
            }
            let application = if spec { app.as_deref() } else { None };
            execute::batches(&suite, &mut selected, &exe, application, &tmp.0, opts.jobs);
        }
        records.extend(selected.into_iter().map(|(_, r)| r));
    }
    if records.is_empty() {
        return Err("一致するテストがありません".into());
    }
    let table = if let Some(tmp) = tmp
        && opts.coverage
    {
        Some(coverage.summary(&p.root, &tmp.0.join("coverage"), colors(io::stderr()))?)
    } else {
        None
    };
    Ok(report::render(&records, &opts, table))
}
