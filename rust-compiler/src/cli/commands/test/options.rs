use super::Result;
use std::thread;

#[derive(Default)]
pub(super) struct Options {
    pub(super) jobs: usize,
    pub(super) coverage: bool,
    pub(super) release: bool,
    pub(super) spec: bool,
    pub(super) all: bool,
    pub(super) list: bool,
    pub(super) json: bool,
    pub(super) junit: bool,
    pub(super) filter: Option<String>,
}
impl Options {
    pub(super) fn parse(args: &[String]) -> Result<Self> {
        let mut opts = Self {
            jobs: thread::available_parallelism()
                .map_or(1, usize::from)
                .min(8),
            spec: args[0] == "spec",
            ..Default::default()
        };
        let mut args = args.iter().skip(1);
        while let Some(arg) = args.next() {
            match arg.as_str() {
                "--jobs" if !opts.spec => {
                    opts.jobs = args
                        .next()
                        .and_then(|n| n.parse().ok())
                        .filter(|n| (1..=256).contains(n))
                        .ok_or("--jobs は 1〜256 です")?
                }
                "--coverage" if !opts.spec => opts.coverage = true,
                "--release" => opts.release = true,
                "--all" if !opts.spec => opts.all = true,
                "--list" => opts.list = true,
                "--json" if !opts.junit => opts.json = true,
                "--junit" if !opts.json => opts.junit = true,
                s if !s.starts_with('-') && opts.filter.is_none() => opts.filter = Some(s.into()),
                _ => return Err(format!("不正なテスト引数: {arg}")),
            }
        }
        Ok(opts)
    }
}
