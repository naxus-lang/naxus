//! Transport for the self-hosted SDK. No project discovery in the client.
use super::*;
use crate::protocol::{self, Answer, Kind, SourceSpan, Symbol};
use std::{
    cell::OnceCell,
    fs, io,
    path::Path,
    process::{Command, Stdio},
    sync::atomic::{AtomicU64, Ordering},
    time::{Duration, Instant},
};
use tower_lsp::lsp_types::{Diagnostic, DiagnosticSeverity};

#[cfg(unix)]
pub(super) mod daemon;

// The revision covers all open buffers, including dirty dependencies.
// Dropping the async caller cancels the blocking request.
pub(super) struct SnapshotId {
    state: Arc<diagnostics::Diagnostics>,
    pub(super) generation: u64,
    caller: std::sync::Weak<()>,
}

impl SnapshotId {
    pub(super) fn capture(state: &Arc<diagnostics::Diagnostics>, caller: &Arc<()>) -> Self {
        Self {
            state: state.clone(),
            generation: state.generation.load(Ordering::SeqCst),
            caller: Arc::downgrade(caller),
        }
    }

    pub(super) fn stale(&self) -> bool {
        self.caller.upgrade().is_none()
            || self.generation != self.state.generation.load(Ordering::SeqCst)
    }
}

fn command(bin: &Path) -> Command {
    let mut command = Command::new(bin);
    // Editor requests use an absolute executable and resolve packages in
    // its own SDK. Keep the workspace's build settings out of the child.
    command.env_clear();
    for key in [
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "SystemRoot",
    ] {
        if let Some(value) = std::env::var_os(key) {
            command.env(key, value);
        }
    }
    command
}

fn bundled(executable: &Path) -> io::Result<PathBuf> {
    let bin = executable
        .parent()
        .ok_or_else(|| io::Error::other("missing SDK bin directory"))?;
    let editor = bin.join("naxus-editor");
    let marker = bin
        .parent()
        .ok_or_else(|| io::Error::other("missing SDK directory"))?
        .join("lib/naxus-editor-v2");
    if !marker.is_file() || !editor.is_file() {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            format!(
                "missing SDK naxus-editor or lib/naxus-editor-v2 beside {}",
                executable.display()
            ),
        ));
    }
    Ok(editor)
}

pub(super) fn analyzer() -> io::Result<PathBuf> {
    let server = std::env::current_exe()?;
    // A Cargo build can select a development SDK explicitly. Installed
    // servers must not borrow another installation, even if incomplete.
    if server.parent().and_then(Path::file_name) != Some("bin".as_ref())
        && let Some(path) = std::env::var_os("NAXUS_ANALYZER")
    {
        let path = PathBuf::from(path);
        if !path.is_absolute() || path.file_name() != Some("naxus-editor".as_ref()) {
            return Err(io::Error::other(
                "NAXUS_ANALYZER must be an absolute SDK naxus-editor path",
            ));
        }
        return bundled(&path);
    }
    bundled(&server)
}

pub(super) fn rpc_error(error: io::Error) -> tower_lsp::jsonrpc::Error {
    tower_lsp::jsonrpc::Error {
        message: format!("Naxus analyzer: {error}").into(),
        ..tower_lsp::jsonrpc::Error::internal_error()
    }
}

pub(super) struct Snapshot(PathBuf);
impl Drop for Snapshot {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
impl Snapshot {
    #[cfg(test)]
    pub(super) fn path(&self) -> &Path {
        &self.0
    }

    pub(super) fn new() -> io::Result<Self> {
        static SEQ: AtomicU64 = AtomicU64::new(0);
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        loop {
            let dir = std::env::temp_dir().join(format!(
                "naxus-lsp-{}-{}",
                std::process::id(),
                SEQ.fetch_add(1, Ordering::Relaxed)
            ));
            match builder.create(&dir) {
                Ok(()) => return Ok(Self(dir)),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e),
            }
        }
    }
}

// No temporary directory is needed for saved files. Build one overlay set
// per diagnostic pass, keeping it alive until all requests finish.
#[derive(Default)]
struct Overlays {
    dir: Option<Snapshot>,
    paths: Vec<PathBuf>,
}

impl Overlays {
    fn prepare(buffers: &Buffers) -> io::Result<Self> {
        let mut result = Self::default();
        for (i, (uri, doc)) in buffers.iter().enumerate() {
            let text = doc.text.as_ref();
            let Some(original) = uri_to_path(uri) else {
                continue;
            };
            if !original.is_file() || fs::read(&original).as_deref().ok() == Some(text.as_bytes()) {
                continue;
            }
            if result.dir.is_none() {
                result.dir = Some(Snapshot::new()?);
            }
            let overlay = result.dir.as_ref().unwrap().0.join(i.to_string());
            fs::write(&overlay, text)?;
            result.paths.extend([original, overlay]);
        }
        Ok(result)
    }

    fn run(
        &self,
        bin: &Path,
        file: &Path,
        mode: &str,
        cursor: usize,
        snapshot: &SnapshotId,
    ) -> io::Result<(bool, String)> {
        #[cfg(unix)]
        if let Some(result) = daemon::run(bin, file, mode, cursor, &self.paths, snapshot) {
            return Ok(result);
        }
        if snapshot.stale() {
            return Err(io::ErrorKind::Interrupted.into());
        }
        #[cfg(unix)]
        let (reader, writer) = std::os::unix::net::UnixStream::pair()?;
        #[cfg(unix)]
        let output = Stdio::from(std::os::fd::OwnedFd::from(writer));
        #[cfg(not(unix))]
        let output = Stdio::piped();
        let mut command = command(bin);
        let mut child = command
            .arg("editor")
            .arg(file)
            .arg(mode)
            .arg(cursor.to_string())
            .args(&self.paths)
            .stdin(Stdio::null())
            .stdout(output)
            .stderr(Stdio::null())
            .spawn()?;
        // Command retains its copy of the socket until dropped. EOF must
        // depend only on the writer in the child.
        drop(command);
        let deadline = Instant::now() + Duration::from_secs(30);
        #[cfg(unix)]
        let data = read_output(reader, deadline);
        #[cfg(not(unix))]
        let data = read_output(&mut child, deadline);
        let result = data.and_then(|data| finish(&mut child, deadline, data));
        if result.is_err() {
            let _ = child.kill();
            let _ = child.wait();
        }
        result
    }
}

// Drain stdout as the child writes it. Waiting for the process first could
// deadlock on a large completion list. One deadline covers EOF and exit.
const MAX_OUTPUT: usize = 16 * 1024 * 1024;

fn timed_out() -> io::Error {
    io::Error::new(io::ErrorKind::TimedOut, "Naxus analysis timed out")
}

#[cfg(unix)]
fn read_output(
    mut reader: std::os::unix::net::UnixStream,
    deadline: Instant,
) -> io::Result<String> {
    use std::io::Read;
    let mut data = Vec::new();
    let mut block = [0; 8192];
    loop {
        let left = deadline
            .checked_duration_since(Instant::now())
            .ok_or_else(timed_out)?;
        if left.is_zero() {
            return Err(timed_out());
        }
        if let Err(error) = reader.set_read_timeout(Some(left)) {
            // On Darwin the peer can close between reads. SO_RCVTIMEO then
            // returns EINVAL even with unread data. Drain through EOF without
            // risking an unbounded read if the error had another cause.
            if error.kind() != io::ErrorKind::InvalidInput {
                return Err(error);
            }
            reader.set_nonblocking(true)?;
        }
        match reader.read(&mut block) {
            Ok(0) => break,
            Ok(n) if n + data.len() <= MAX_OUTPUT => data.extend_from_slice(&block[..n]),
            Ok(_) => {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "oversize analyzer output",
                ));
            }
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => return Err(timed_out()),
            Err(e) => return Err(e),
        }
    }
    String::from_utf8(data).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))
}

#[cfg(not(unix))]
fn read_output(child: &mut std::process::Child, deadline: Instant) -> io::Result<String> {
    use std::io::Read;
    use std::sync::mpsc;

    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| io::Error::other("missing analyzer output"))?;
    let (tx, rx) = mpsc::sync_channel(1);
    std::thread::Builder::new().spawn(move || {
        let mut data = String::new();
        let result = stdout.take(MAX_OUTPUT as u64 + 1).read_to_string(&mut data);
        let _ = tx.send(result.map(|_| data));
    })?;

    let data = rx
        .recv_timeout(deadline.saturating_duration_since(Instant::now()))
        .map_err(|error| match error {
            mpsc::RecvTimeoutError::Timeout => timed_out(),
            _ => io::Error::other("analyzer output disconnected"),
        })??;
    if data.len() > MAX_OUTPUT {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "oversize analyzer output",
        ));
    }
    Ok(data)
}

fn finish(
    child: &mut std::process::Child,
    deadline: Instant,
    data: String,
) -> io::Result<(bool, String)> {
    let mut spins = 0;
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok((status.success(), data));
        }
        if Instant::now() >= deadline {
            return Err(timed_out());
        }
        if spins < 4 {
            spins += 1;
            std::thread::yield_now();
        } else {
            std::thread::sleep(Duration::from_micros(250));
        }
    }
}

fn source(path: &Path, document: Option<&Document>) -> Option<String> {
    if let Some(doc) = document {
        return Some(doc.text.to_string());
    }
    fs::read_to_string(path).ok()
}
fn span(text: &str, offset: usize) -> SourceSpan {
    let mut pos = SourceSpan { line: 1, column: 1 };
    for c in text.chars().take(offset) {
        if c == '\n' {
            pos.line += 1;
            pos.column = 1;
        } else {
            pos.column += 1;
        }
    }
    pos
}
pub(super) fn query(
    bin: &Path,
    file: &Path,
    buffers: &Buffers,
    cursor: usize,
    kind: Query,
    snapshot: &SnapshotId,
) -> io::Result<Option<Answer>> {
    let mode = match kind {
        Query::Complete => "complete",
        Query::Inspect => "inspect",
        Query::Call => "call",
    };
    let response = Overlays::prepare(buffers)?.run(bin, file, mode, cursor, snapshot);
    if snapshot.stale() {
        return Ok(None);
    }
    let (ok, data) = response?;
    if !ok {
        return Ok(None);
    }
    decode(&data, buffers)
        .map(Some)
        .ok_or_else(|| io::Error::other("invalid editor response"))
}

fn decode(data: &str, buffers: &Buffers) -> Option<Answer> {
    let mut answer = Answer::default();
    let mut rows = data.lines();
    while let Some(tag) = rows.next() {
        match tag {
            "argument" => answer.argument = rows.next()?.parse().ok()?,
            "replace" => answer.replace = rows.next()?.parse().ok()?,
            "symbol" => {
                let kind = match rows.next()? {
                    "type" => Kind::Type,
                    "method" => Kind::Method,
                    "field" => Kind::Field,
                    "variable" => Kind::Variable,
                    "path" => Kind::Path,
                    "decorator" => Kind::Decorator,
                    _ => return None,
                };
                let mut symbol = Symbol {
                    name: rows.next()?.into(),
                    kind,
                    detail: rows.next()?.into(),
                    parameters: vec![],
                    target: None,
                };
                let path = PathBuf::from(rows.next()?);
                let start = rows.next()?.parse().ok()?;
                let count: usize = rows.next()?.parse().ok()?;
                for _ in 0..count {
                    symbol.parameters.push(rows.next()?.to_owned());
                }
                if path.is_absolute()
                    && let Some(uri) = path_to_uri(&path)
                    && let Some(text) = source(&path, buffers.get(&uri))
                {
                    symbol.target = Some((path, span(&text, start)));
                }
                answer.symbols.push(symbol);
            }
            _ => return None,
        }
    }
    Some(answer)
}

// The SDK can return a physical path (e.g. /private/var) for a document
// opened through a symlink. Resolve only within this analysis snapshot.
// Preserve exact URIs and never choose arbitrarily between two aliases.
struct DiagnosticFiles<'a> {
    buffers: &'a Buffers,
    physical: OnceCell<HashMap<PathBuf, Option<&'a Url>>>,
}

impl<'a> DiagnosticFiles<'a> {
    fn new(buffers: &'a Buffers) -> Self {
        Self {
            buffers,
            physical: OnceCell::new(),
        }
    }

    fn target(&self, path: &Path) -> Option<Url> {
        let direct = path_to_uri(path)?;
        if self.buffers.contains_key(&direct) {
            return Some(direct);
        }
        let physical = self.physical.get_or_init(|| {
            let mut paths = HashMap::new();
            for uri in self.buffers.keys() {
                if let Some(file) = uri_to_path(uri).and_then(|p| p.canonicalize().ok()) {
                    paths
                        .entry(file)
                        .and_modify(|entry| *entry = None)
                        .or_insert(Some(uri));
                }
            }
            paths
        });
        let opened = physical
            .get(path)
            .or_else(|| physical.get(&path.canonicalize().ok()?));
        match opened {
            Some(Some(uri)) => Some((*uri).clone()),
            _ => Some(direct),
        }
    }

    fn text(&self, path: &Path) -> Option<String> {
        source(path, self.buffers.get(&self.target(path)?))
    }
}

fn reports(
    file: &Path,
    data: &str,
    files: &DiagnosticFiles<'_>,
    success: bool,
) -> Vec<ProjectDiagnostic> {
    let mut origin = file;
    let mut rows = data.lines().peekable();
    while rows.peek() == Some(&"source") {
        rows.next();
        if let Some(path) = rows.next() {
            origin = Path::new(path);
        }
    }
    let mut items = vec![];
    while let Some(first) = rows.next() {
        if first == "parse" || first == "lex" {
            let mut d = ProjectDiagnostic::opaque(origin, format!("Naxus {first} error"));
            if let Some(offset) = rows.next().and_then(|s| s.parse().ok())
                && let Some(text) = files.text(origin)
            {
                let pos = span(&text, offset);
                d.line = Some(pos.line);
                d.column = Some(pos.column);
            }
            items.push(d);
            break;
        }
        if Path::new(first).is_absolute()
            && let (Some(line), Some(col), Some(msg)) = (rows.next(), rows.next(), rows.next())
        {
            let mut d = ProjectDiagnostic::opaque(Path::new(first), msg.to_owned());
            d.line = line.parse().ok();
            d.column = col.parse().ok();
            if rows.peek() == Some(&"span") {
                rows.next();
                d.length = rows.next().and_then(|s| s.parse().ok());
            }
            if rows.peek() == Some(&"warning") {
                rows.next();
                d.severity = DiagnosticSeverity::WARNING;
            }
            items.push(d);
        } else {
            items.push(ProjectDiagnostic::opaque(file, first.to_string()));
            break;
        }
    }
    if items.is_empty() && !success {
        items.push(ProjectDiagnostic::opaque(
            file,
            "Naxus analysis failed".into(),
        ));
    }
    items
}
pub(super) fn diagnostics(
    buffers: &Buffers,
    snapshot: &SnapshotId,
) -> HashMap<Url, Vec<Diagnostic>> {
    let mut result = HashMap::<Url, Vec<Diagnostic>>::new();
    let files = DiagnosticFiles::new(buffers);
    let overlays = analyzer().and_then(|bin| Ok((bin, Overlays::prepare(buffers)?)));
    for uri in buffers.keys() {
        let Some(file) = uri_to_path(uri) else {
            continue;
        };
        result.entry(uri.clone()).or_default();
        let issues = match overlays
            .as_ref()
            .map_err(|e| io::Error::new(e.kind(), e.to_string()))
            .and_then(|(bin, s)| s.run(bin, &file, "diagnostics", 0, snapshot))
        {
            Ok((success, data)) => reports(&file, &data, &files, success),
            Err(e) => vec![ProjectDiagnostic::opaque(
                &file,
                format!("Naxus analyzer: {e}"),
            )],
        };
        for issue in issues {
            let Some(target) = files.target(&issue.file) else {
                continue;
            };
            let diag = match buffers.get(&target) {
                Some(doc) => protocol::to_lsp_for_source(&issue, &doc.text),
                None => protocol::to_lsp_diagnostic(&issue),
            };
            let out = result.entry(target).or_default();
            if !out.contains(&diag) {
                out.push(diag);
            }
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    fn document(text: &str) -> Document {
        Document {
            revision: Revision {
                opened: 1,
                version: 1,
            },
            text: text.into(),
        }
    }

    #[cfg(unix)]
    #[test]
    fn analyzer_output_survives_peer_close_before_read() {
        use std::io::Write;
        let (reader, mut writer) = std::os::unix::net::UnixStream::pair().unwrap();
        let response = "symbol\nmethod\nequal\n";
        writer.write_all(response.as_bytes()).unwrap();
        drop(writer);
        let deadline = Instant::now() + Duration::from_secs(1);
        assert_eq!(read_output(reader, deadline).unwrap(), response);
    }

    #[test]
    fn missing_sdk_never_uses_another_cli() {
        let snapshot = Snapshot::new().unwrap();
        let bin = snapshot.0.join("bin");
        fs::create_dir(&bin).unwrap();
        fs::create_dir(snapshot.0.join("lib")).unwrap();
        let server = bin.join("naxus-lsp");
        fs::write(bin.join("naxus"), "").unwrap();
        assert!(bundled(&server).is_err());
        fs::write(snapshot.0.join("lib/naxus-editor-v2"), "").unwrap();
        assert!(bundled(&server).is_err());
        fs::write(bin.join("naxus-editor"), "").unwrap();
        assert_eq!(bundled(&server).unwrap(), bin.join("naxus-editor"));
    }

    #[test]
    fn dirty_overlay_keeps_original_intact() {
        let snapshot = Snapshot::new().unwrap();
        let file = snapshot.0.join("main.nx");
        fs::write(&file, "saved").unwrap();
        let buffers = HashMap::from([(path_to_uri(&file).unwrap(), document("unsaved"))]);
        let overlays = Overlays::prepare(&buffers).unwrap();
        assert_eq!(fs::read_to_string(&overlays.paths[1]).unwrap(), "unsaved");
        assert_eq!(fs::read_to_string(file).unwrap(), "saved");
    }

    #[test]
    fn imported_warning_does_not_change_the_next_diagnostic() {
        let entry = Path::new("/src/main.nx");
        let data = "/src/tagged.nx\n1\n2\nmarker\nspan\n3\nwarning\n/src/main.nx\n2\n4\nbad\n";
        let issues = reports(entry, data, &DiagnosticFiles::new(&Buffers::new()), false);
        assert_eq!(issues.len(), 2);
        assert_eq!(issues[0].file, Path::new("/src/tagged.nx"));
        assert_eq!(issues[0].length, Some(3));
        assert_eq!(issues[0].severity, DiagnosticSeverity::WARNING);
        assert_eq!(issues[1].file, entry);
        assert_eq!(issues[1].severity, DiagnosticSeverity::ERROR);
    }

    #[test]
    fn successful_analysis_can_have_only_source_records() {
        let entry = Path::new("/src/main.nx");
        let data = "source\n/src/main.nx\nsource\n/src/service.nx\n";
        let buffers = Buffers::new();
        let files = DiagnosticFiles::new(&buffers);
        assert!(reports(entry, data, &files, true).is_empty());
        assert_eq!(reports(entry, data, &files, false).len(), 1);
    }

    #[cfg(unix)]
    #[test]
    fn physical_path_cannot_select_one_of_two_aliases_by_hash_order() {
        let root = Snapshot::new().unwrap();
        let file = root.path().join("main.nx");
        fs::write(&file, "saved").unwrap();
        let physical = file.canonicalize().unwrap();
        let direct = path_to_uri(&physical).unwrap();
        let mut buffers = Buffers::new();
        for name in ["first.nx", "second.nx"] {
            let alias = root.path().join(name);
            std::os::unix::fs::symlink(&physical, &alias).unwrap();
            buffers.insert(path_to_uri(&alias).unwrap(), document(name));
        }
        let files = DiagnosticFiles::new(&buffers);
        assert_eq!(files.target(&physical).unwrap(), direct);
        assert_eq!(files.text(&physical).unwrap(), "saved");
        for uri in buffers.keys() {
            assert_eq!(files.target(&uri_to_path(uri).unwrap()).as_ref(), Some(uri));
        }
    }

    #[test]
    fn syntax_error_uses_the_last_source_and_the_dirty_text() {
        let snapshot = Snapshot::new().unwrap();
        let entry = snapshot.0.join("main.nx");
        let file = snapshot.0.join("service.nx");
        let buffers = HashMap::from([(path_to_uri(&file).unwrap(), document("abc\n𠮷x"))]);
        let data = format!(
            "source\n{}\nsource\n{}\nparse\n5\n",
            entry.display(),
            file.display()
        );
        let issues = reports(&entry, &data, &DiagnosticFiles::new(&buffers), false);
        assert_eq!(issues.len(), 1);
        assert_eq!(issues[0].file, file);
        assert_eq!((issues[0].line, issues[0].column), (Some(2), Some(2)));
    }
}
