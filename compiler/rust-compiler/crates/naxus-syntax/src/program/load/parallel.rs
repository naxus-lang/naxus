//! Prefetch unbound files. Registration, diagnostics and traversal stay on the caller.
use super::{LoadError, SourceLoader, import_files, load_with_detailed};
use crate::ast::{ImportDecl, Program, SourceFile};
use crate::parser::Parser;
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, mpsc};
use std::time::{Duration, Instant};

/// Upper bound shared by the public loader and CLI. Includes the calling thread.
pub const MAX_PARSE_JOBS: usize = 64;

#[derive(Default)]
pub struct Work {
    pub read: Duration,
    pub lex: Duration,
    pub parse: Duration,
}

type Parsed = Result<SourceFile, LoadError>;
type Task = (PathBuf, mpsc::Sender<(Parsed, Work)>);

fn process(path: &Path) -> (Parsed, Work) {
    let mut work = Work::default();
    let result = (|| {
        let start = Instant::now();
        let source = std::fs::read_to_string(path)
            .map_err(|_| format!("ファイルを読めません: {}", path.display()))?;
        work.read = start.elapsed();
        let start = Instant::now();
        let message = |e| LoadError::Parse(path.to_owned(), e);
        let mut parser = Parser::new(&source).map_err(message)?;
        work.lex = start.elapsed();
        let start = Instant::now();
        let unit = parser.parse_source_file().map_err(message)?;
        work.parse = start.elapsed();
        Ok(unit)
    })();
    (result, work)
}

struct Pool<'a> {
    send: mpsc::Sender<Task>,
    pending: HashMap<PathBuf, mpsc::Receiver<(Parsed, Work)>>,
    seen: HashSet<PathBuf>,
    limit: usize,
    work: &'a mut Work,
}

impl SourceLoader for Pool<'_> {
    fn load_source_detailed(&mut self, path: &Path) -> Parsed {
        self.seen.insert(path.to_owned());
        let (result, work) = match self.pending.remove(path) {
            Some(rx) => rx
                .recv()
                .map_err(|_| "解析ワーカーが停止しました".to_owned())?,
            None => process(path),
        };
        self.work.read += work.read;
        self.work.lex += work.lex;
        self.work.parse += work.parse;
        result
    }

    fn prepare_imports(
        &mut self,
        from: &Path,
        imports: &[ImportDecl],
    ) -> Vec<Result<Vec<PathBuf>, String>> {
        // The caller processes the first dependency while siblings run in the pool.
        let mut first = true;
        imports
            .iter()
            .map(|import| {
                let paths = import_files(from, &import.path, import.names.is_empty())?;
                for path in &paths {
                    if self.pending.len() >= self.limit {
                        break;
                    }
                    if self.seen.contains(path) || self.pending.contains_key(path) {
                        continue;
                    }
                    if first {
                        first = false;
                        continue;
                    }
                    let (tx, rx) = mpsc::channel();
                    self.send
                        .send((path.clone(), tx))
                        .map_err(|_| "解析ワーカーが停止しました")?;
                    self.pending.insert(path.clone(), rx);
                }
                Ok(paths)
            })
            .collect()
    }
}

pub fn load_parallel(entry: &Path, jobs: usize, work: &mut Work) -> Result<Program, String> {
    load_parallel_detailed(entry, jobs, work).map_err(LoadError::legacy)
}

pub fn load_parallel_detailed(
    entry: &Path,
    jobs: usize,
    work: &mut Work,
) -> Result<Program, LoadError> {
    if !(1..=MAX_PARSE_JOBS).contains(&jobs) {
        return Err(LoadError::Message(format!(
            "解析並列度は 1〜{MAX_PARSE_JOBS} です"
        )));
    }
    let (send, recv) = mpsc::channel::<Task>();
    let recv = Mutex::new(recv);
    std::thread::scope(|scope| {
        for _ in 1..jobs {
            let recv = &recv;
            std::thread::Builder::new()
                .stack_size(8 * 1024 * 1024)
                .spawn_scoped(scope, move || {
                    loop {
                        let task = recv.lock().unwrap().recv();
                        let Ok((path, reply)) = task else { break };
                        let _ = reply.send(process(&path));
                    }
                })
                .map_err(|e| e.to_string())?;
        }
        let mut pool = Pool {
            send,
            pending: HashMap::new(),
            seen: HashSet::new(),
            limit: if jobs == 1 { 0 } else { jobs * 8 },
            work,
        };
        load_with_detailed(entry, &mut pool)
    })
}
