//! Native test suites. Compile once per file, spawn a fresh process per case.
mod coverage;
use crate::{DiStorage, Timings, codegen, native, project::Commands};
use naxus_syntax::{
    manifest::{Project, test_path},
    testing::{Case, Suite},
};
use std::{
    env, fs,
    io::{self, IsTerminal, Write},
    net::{TcpListener, TcpStream},
    path::{Path, PathBuf},
    process::{Child, Command, ExitCode, ExitStatus, Stdio},
    thread,
    time::{Duration, Instant},
};

type Result<T> = std::result::Result<T, String>;
fn err(e: io::Error) -> String {
    e.to_string()
}

struct Temp(PathBuf);
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
struct Process(Child);
impl Drop for Process {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[derive(Default)]
struct Options {
    jobs: usize,
    coverage: bool,
    release: bool,
    spec: bool,
    all: bool,
    list: bool,
    json: bool,
    junit: bool,
    filter: Option<String>,
}
impl Options {
    fn parse(args: &[String]) -> Result<Self> {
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

fn discover(dir: &Path, files: &mut Vec<PathBuf>) -> Result<()> {
    if dir.is_symlink() {
        return Err(format!("リンクされたテストディレクトリ: {}", dir.display()));
    }
    if !dir.exists() {
        return Ok(());
    }
    for item in fs::read_dir(dir).map_err(err)? {
        let item = item.map_err(err)?;
        let ty = item.file_type().map_err(err)?;
        let path = item.path();
        if ty.is_dir() && !path.join("naxus.toml").exists() {
            discover(&path, files)?
        }
        if ty.is_file() && test_path(&path) {
            files.push(path)
        }
    }
    Ok(())
}

fn spawn(cmd: &mut Command, dir: &Path, name: &str) -> Result<Process> {
    let sink = |ext: &str| fs::File::create(dir.join(format!("{name}.{ext}"))).map_err(err);
    cmd.stdin(Stdio::null())
        .stdout(sink("out")?)
        .stderr(sink("err")?)
        .spawn()
        .map(Process)
        .map_err(err)
}
fn wait(child: &mut Process, start: Instant, ms: u64) -> Result<ExitStatus> {
    loop {
        if let Some(status) = child.0.try_wait().map_err(err)? {
            return Ok(status);
        }
        if start.elapsed().as_millis() >= ms as u128 {
            return Err(format!("timeout ({ms} ms)"));
        }
        thread::sleep(Duration::from_millis(2));
    }
}
fn execute(
    suite: &Suite,
    id: usize,
    case: &Case,
    exe: &Path,
    app: Option<&Path>,
    dir: &Path,
) -> Result<()> {
    let mut cmd = Command::new(exe);
    cmd.env("NAXUS_CASE", id.to_string())
        .env_remove("NAXUS_APP_PORT")
        .env_remove("NAXUS_APP_STDOUT")
        .env_remove("NAXUS_APP_EXIT");
    cmd.env("NAXUS_COVERAGE", dir.parent().unwrap().join("coverage"));
    let start = Instant::now();
    let mut _server = None;
    if let Some(app) = app {
        let mut application = Command::new(app);
        application.env("NAXUS_ENV", "spec");
        if let Some(port) = suite.port {
            let addr = ([127, 0, 0, 1], port).into();
            drop(TcpListener::bind::<std::net::SocketAddr>(addr).map_err(err)?);
            let mut process = spawn(&mut application, dir, "app")?;
            loop {
                if process.0.try_wait().map_err(err)?.is_some() {
                    return Err("server exited before readiness".into());
                }
                if TcpStream::connect_timeout(&addr, Duration::from_millis(50)).is_ok() {
                    break;
                }
                if start.elapsed().as_millis() >= case.timeout as u128 {
                    return Err("server startup timeout".into());
                }
                thread::sleep(Duration::from_millis(10));
            }
            cmd.env("NAXUS_APP_PORT", port.to_string());
            _server = Some(process);
        } else {
            let mut child = spawn(&mut application, dir, "app")?;
            let status = wait(&mut child, start, case.timeout)?;
            let code = status.code().ok_or("application terminated by signal")?;
            cmd.env("NAXUS_APP_STDOUT", dir.join("app.out"))
                .env("NAXUS_APP_EXIT", code.to_string());
        }
    }
    let mut child = spawn(&mut cmd, dir, "case")?;
    let status = wait(&mut child, start, case.timeout)?;
    if status.success() {
        Ok(())
    } else {
        Err(format!("{status}"))
    }
}

struct Report {
    file: PathBuf,
    case: Case,
    failure: Option<String>,
}
impl Report {
    fn name(&self) -> String {
        format!(
            "{}:{} {} — {}",
            self.file.display(),
            self.case.line,
            self.case.method,
            self.case.label
        )
    }
}

fn colors(stream: impl IsTerminal) -> bool {
    stream.is_terminal()
        && env::var_os("NO_COLOR").is_none_or(|s| s.is_empty())
        && env::var("TERM").as_deref() != Ok("dumb")
}
fn paint(s: &str, code: u8, color: bool) -> String {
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

fn json(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' | '\\' => {
                out.push('\\');
                out.push(c)
            }
            c if c < ' ' => out.push_str(&format!("\\u{:04x}", c as u32)),
            _ => out.push(c),
        }
    }
    out.push('"');
    out
}
fn xml(s: &str) -> String {
    s.chars()
        .filter(|c| !c.is_control() || matches!(c, '\t' | '\n' | '\r'))
        .collect::<String>()
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}
fn report(records: &[Report], opts: &Options, coverage: Option<String>) -> ExitCode {
    let failed = records.iter().filter(|r| r.failure.is_some()).count();
    let skipped = records.iter().filter(|r| r.case.skip).count();
    let count = records.len();
    if opts.json {
        print!("[")
    }
    if opts.junit {
        println!(
            "<testsuite name=\"naxus\" tests=\"{count}\" failures=\"{failed}\" skipped=\"{skipped}\">"
        )
    }
    if !opts.json && !opts.junit && !opts.list {
        suites(records);
    } else {
        for (i, r) in records.iter().enumerate() {
            let state = if r.case.skip {
                "skipped"
            } else if opts.list {
                "listed"
            } else if r.failure.is_some() {
                "failed"
            } else {
                "passed"
            };
            let detail = r.failure.as_deref().unwrap_or_default();
            if opts.json {
                if i != 0 {
                    print!(",")
                }
                print!(
                    "{{\"name\":{},\"status\":\"{state}\",\"message\":{}}}",
                    json(&r.name()),
                    json(detail)
                );
            } else if opts.junit {
                print!("<testcase name=\"{}\">", xml(&r.name()));
                if r.case.skip {
                    print!("<skipped/>")
                } else if r.failure.is_some() {
                    print!("<failure>{}</failure>", xml(detail))
                }
                println!("</testcase>");
            } else {
                println!("{state} {}", r.name());
            }
        }
    }
    if opts.json {
        println!("]")
    } else if opts.junit {
        println!("</testsuite>")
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

pub fn run(p: &Project, args: &[String], timing: &mut Timings) -> Result<ExitCode> {
    let opts = Options::parse(args)?;
    let mut files = vec![];
    for dir in ["src", "spec", "tests"] {
        discover(Path::new(dir), &mut files)?
    }
    files.sort();
    let mut records = vec![];
    let mut app = None;
    let tmp = env::temp_dir().join(format!(
        "naxus-test-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos()
    ));
    fs::create_dir(&tmp).map_err(err)?;
    let tmp = Temp(tmp);
    let mut coverage = coverage::Coverage::default();
    if opts.coverage && !opts.list {
        coverage.index(&p.root.join("src"))?
    }
    files.sort_by_key(|p| p.starts_with("spec"));
    for path in files {
        let spec = path.to_string_lossy().ends_with(".spec.nx");
        if !path.starts_with(if spec { "spec" } else { "src" }) {
            return Err(format!(
                "{}: src/**/*.test.nx または spec/**/*.spec.nx に配置してください",
                path.display()
            ));
        }
        if !opts.all && spec != opts.spec {
            continue;
        }
        let suite = Suite::read(p, &path)?;
        let mut built = false;
        let mut selected = Vec::new();
        let exe = tmp.0.join("test");
        for (id, case) in suite.cases.iter().enumerate() {
            let result = Report {
                file: path.clone(),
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
            if !case.skip && !opts.list {
                if !built {
                    let mut program = suite.program()?;
                    if opts.coverage && !spec {
                        coverage.instrument(&suite, &mut program)
                    }
                    let (program, di) = naxus_syntax::diagnostic::analyze_program(
                        program,
                        |w| eprintln!("{w}"),
                        |_| {},
                    )
                    .map_err(|e| e.to_string())?;
                    let ir = tmp.0.join("main.ll");
                    fs::write(&ir, codegen::emit_checked(&program, &di, DiStorage::Arena)?)
                        .map_err(err)?;
                    let rt = naxus_syntax::load::sdk_root()
                        .ok_or("SDK が見つかりません")?
                        .join("runtime/naxus_test.c");
                    native::link(&ir, &exe, opts.release, p.profile(opts.release).1, &[rt])?;
                    if spec && app.is_none() {
                        p.main()?;
                        app = Some(p.build(opts.release, &[], timing)?);
                    }
                    built = true;
                }
            }
            selected.push((id, result));
        }
        // Keep server ports and external fixtures exclusive. Unit cases can
        // execute concurrently, but their reports retain declaration order.
        let application = if spec { app.as_deref() } else { None };
        for batch in selected.chunks_mut(if spec { 1 } else { opts.jobs }) {
            thread::scope(|scope| {
                for (id, result) in batch {
                    if result.case.skip || opts.list {
                        continue;
                    }
                    let id = *id;
                    let task = Temp(tmp.0.join(format!("case-{id}")));
                    let (suite, exe) = (&suite, &exe);
                    scope.spawn(move || {
                        let dir = &task.0;
                        if let Err(e) = fs::create_dir(dir) {
                            result.failure = Some(err(e));
                            return;
                        }
                        if let Err(mut e) =
                            execute(suite, id, &suite.cases[id], exe, application, dir)
                        {
                            for log in ["case.err", "case.out", "app.err", "app.out"] {
                                if let Ok(text) = fs::read_to_string(dir.join(log))
                                    && !text.is_empty()
                                {
                                    e.push('\n');
                                    e.push_str(&text)
                                }
                            }
                            result.failure = Some(e)
                        }
                        drop(task);
                    });
                }
            });
        }
        records.extend(selected.into_iter().map(|(_, r)| r));
    }
    if records.is_empty() {
        return Err("一致するテストがありません".into());
    }
    let table = if opts.coverage && !opts.list {
        Some(coverage.summary(&p.root, &tmp.0.join("coverage"), colors(io::stderr()))?)
    } else {
        None
    };
    Ok(report(&records, &opts, table))
}
