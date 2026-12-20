use super::{Result, err, report::Report, workspace::Temp};
use naxus_syntax::testing::{Case, Suite};
use std::{
    fs,
    net::{TcpListener, TcpStream},
    path::Path,
    process::{Child, Command, ExitStatus, Stdio},
    thread,
    time::{Duration, Instant},
};

struct Process(Child);
impl Drop for Process {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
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

pub(super) fn batches(
    suite: &Suite,
    selected: &mut [(usize, Report)],
    exe: &Path,
    application: Option<&Path>,
    tmp: &Path,
    jobs: usize,
) {
    // Keep server ports and external fixtures exclusive. Unit cases can
    // execute concurrently, but their reports retain declaration order.
    for batch in selected.chunks_mut(if application.is_some() { 1 } else { jobs }) {
        thread::scope(|scope| {
            for (id, result) in batch {
                if result.case.skip {
                    continue;
                }
                let id = *id;
                let task = Temp(tmp.join(format!("case-{id}")));
                scope.spawn(move || {
                    let dir = &task.0;
                    if let Err(e) = fs::create_dir(dir) {
                        result.failure = Some(err(e));
                        return;
                    }
                    if let Err(mut e) = execute(suite, id, &suite.cases[id], exe, application, dir)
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
}
