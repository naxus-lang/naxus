// Exercise the actual analysis and transport. Run with NAXUS_ANALYZER set
// to the editor, and with NAXUS_DAEMON=fresh/reuse for the daemon matrix.
use super::*;
use futures_util::{FutureExt, StreamExt};
use serde_json::{Value, json};
use std::fs;
use tower_lsp::ClientSocket;

const GOOD: &str = "class App { run() { return 0.0; } }";
const BAD: &str = "class App { run() { let value = ; return 0.0; } }";

struct Session {
    service: LspService<Backend>,
    socket: ClientSocket,
    _root: shared::Snapshot,
}

impl Session {
    async fn new(count: usize) -> (Self, Vec<Url>) {
        let (mut service, socket) = LspService::new(Backend::new);
        let init = Request::build("initialize")
            .id(1)
            .params(json!({
                "capabilities":{"textDocument":{"publishDiagnostics":{"versionSupport":true}}}
            }))
            .finish();
        assert!(service.call(init).await.unwrap().unwrap().error().is_none());
        let root = shared::Snapshot::new().unwrap();
        let mut files = vec![];
        for index in 0..count {
            let folder = root.path().join(index.to_string());
            fs::create_dir(&folder).unwrap();
            let file = folder.join("main.nx");
            fs::write(&file, GOOD).unwrap();
            files.push(path_to_uri(&file).unwrap());
        }
        (
            Self {
                service,
                socket,
                _root: root,
            },
            files,
        )
    }

    async fn send(&mut self, method: &'static str, params: Value) {
        let request = Request::build(method).params(params).finish();
        assert!(self.service.call(request).await.unwrap().is_none());
    }

    async fn open(&mut self, uri: &Url, version: i32, text: &str) {
        self.send(
            "textDocument/didOpen",
            json!({
                "textDocument":{"uri":uri,"languageId":"naxus","version":version,"text":text}
            }),
        )
        .await;
    }

    async fn edit(&mut self, uri: &Url, version: i32, text: &str) {
        self.send(
            "textDocument/didChange",
            json!({
                "textDocument":{"uri":uri,"version":version},"contentChanges":[{"text":text}]
            }),
        )
        .await;
    }

    async fn close(&mut self, uri: &Url) {
        self.send("textDocument/didClose", json!({"textDocument":{"uri":uri}}))
            .await;
    }

    async fn receive(&mut self, version: Option<i32>, error: bool) -> Url {
        let request = tokio::time::timeout(Duration::from_secs(10), self.socket.next())
            .await
            .expect("missing notification")
            .unwrap();
        assert_eq!(request.method(), PublishDiagnostics::METHOD);
        let params: PublishDiagnosticsParams =
            serde_json::from_value(request.into_parts().2.unwrap()).unwrap();
        assert_eq!(params.version, version, "{params:?}");
        assert_eq!(params.diagnostics.len(), usize::from(error), "{params:?}");
        if error {
            assert!(
                matches!(
                    params.diagnostics[0].message.as_str(),
                    "Naxus parse error" | "式を書いてください"
                ),
                "{params:?}"
            );
        }
        params.uri
    }

    fn empty(&mut self) {
        assert!(self.socket.next().now_or_never().is_none());
    }

    async fn all(&mut self, files: &[Url], version: i32, error: bool) {
        let mut pending: HashSet<_> = files.iter().collect();
        for _ in files {
            assert!(pending.remove(&self.receive(Some(version), error).await));
        }
        self.empty();
    }
}

// Stop draining the real client queue. In tower-lsp 0.20 two notifications
// have been accepted when the sender first blocks on flush. On this runtime
// the sender cannot resume until the test yields.
#[tokio::test(flavor = "current_thread")]
async fn edits_during_delivery_discard_the_four_unsent_notifications() {
    let (mut session, files) = Session::new(6).await;
    for uri in &files {
        session.open(uri, 1, GOOD).await;
    }
    session.all(&files, 1, false).await;
    for (version, old_error, reopen, close_clear) in [
        (2, true, false, false),
        (4, false, true, false),
        (5, true, true, false),
        (5, false, true, true),
    ] {
        for uri in &files {
            if close_clear {
                session.close(uri).await;
            } else {
                session
                    .edit(uri, version, if old_error { BAD } else { GOOD })
                    .await;
            }
        }
        let old_version = (!close_clear).then_some(version);
        let first = session.receive(old_version, old_error).await;
        let second = session
            .receive(old_version, old_error)
            .now_or_never()
            .unwrap();
        assert_ne!(first, second);
        session.empty();
        let next = if reopen { version } else { version + 1 };
        let text = if old_error { GOOD } else { BAD };
        async {
            for uri in &files {
                if reopen {
                    if !close_clear {
                        session.close(uri).await;
                    }
                    session.open(uri, next, text).await;
                } else {
                    session.edit(uri, next, text).await;
                }
            }
        }
        .now_or_never()
        .expect("publication blocked editing");
        session.empty();
        session.all(&files, next, !old_error).await;
    }
    session.service.inner().shutdown().await.unwrap();
}

// Hold a real result between analysis and the per-document send. Only the
// automatic scheduling is paused, so the exact interleaving needs no timers.
async fn batch(server: &Backend) -> HashMap<Url, Publication> {
    let generation = server.diagnostics.generation.load(Ordering::SeqCst);
    server
        .analyze(generation)
        .await
        .unwrap()
        .into_iter()
        .map(|p| (p.uri.clone(), p))
        .collect()
}

#[cfg(unix)]
#[tokio::test]
async fn alias_keeps_the_open_uri_version_and_unsaved_source() {
    let (mut session, files) = Session::new(2).await;
    let server = session.service.inner().clone();
    let _paused = server.diagnostics.analysis.lock().await;
    let root = session._root.path();
    let alias = root.join("linked");
    std::os::unix::fs::symlink(root.join("0").canonicalize().unwrap(), &alias).unwrap();
    let main = path_to_uri(&alias.join("main.nx")).unwrap();
    let other = &files[1];
    // The saved file is a single line. Offsets and UTF-16 columns must use
    // the edited document, even when the parser reports a physical path.
    let prefix = "class App { run() {\n  console.log(\"猫𠮷\"); let value = ";
    session.open(other, 1, GOOD).await;
    session
        .open(&main, 7, &format!("{prefix}; return 0.0; }} }}"))
        .await;
    let reports = batch(&server).await;
    assert_eq!(reports.len(), 2);
    assert!(reports[other].report.diagnostics.is_empty());
    let item = &reports[&main].report;
    assert_eq!(item.revision.unwrap().version, 7);
    assert_eq!(item.diagnostics.len(), 1);
    let pos = item.diagnostics[0].range.start;
    assert_eq!(pos.line, 1);
    assert_eq!(
        pos.character as usize,
        prefix.lines().last().unwrap().encode_utf16().count()
    );
    session.edit(&main, 8, GOOD).await;
    let mut cleared = batch(&server).await;
    assert_eq!(cleared.len(), 2);
    assert!(server.publish(cleared.remove(&main).unwrap()).await);
    assert_eq!(session.receive(Some(8), false).await, main);
}

#[cfg(unix)]
#[tokio::test]
async fn imported_warning_uses_the_open_alias_and_clears_on_edit() {
    let (mut session, files) = Session::new(1).await;
    let server = session.service.inner().clone();
    let _paused = server.diagnostics.analysis.lock().await;
    let root = session._root.path();
    let src = root.join("0").canonicalize().unwrap();
    let alias = root.join("linked");
    std::os::unix::fs::symlink(&src, &alias).unwrap();
    let main = &files[0];
    let service = path_to_uri(&alias.join("service.nx")).unwrap();
    let app = "import { Service } from './service.nx'; class App {
      constructor(private s: Service) {} run() { return 0.0; } }";
    let good = "import { Tag } from './tag.nx';\nclass Service {}";
    fs::write(src.join("main.nx"), app).unwrap();
    fs::write(src.join("tag.nx"), "@decorator() class Tag {}").unwrap();
    fs::write(src.join("service.nx"), good).unwrap();
    session.open(main, 3, app).await;
    session
        .open(&service, 7, &good.replace("class", "@Tag() class"))
        .await;
    let mut reports = batch(&server).await;
    assert_eq!(reports.len(), 2);
    assert!(reports[main].report.diagnostics.is_empty());
    assert!(server.publish(reports.remove(&service).unwrap()).await);
    let published = session.socket.next().await.unwrap();
    let params: PublishDiagnosticsParams =
        serde_json::from_value(published.into_parts().2.unwrap()).unwrap();
    assert_eq!(params.uri, service);
    assert_eq!(params.version, Some(7));
    assert_eq!(params.diagnostics.len(), 1);
    assert_eq!(
        params.diagnostics[0].severity,
        Some(tower_lsp::lsp_types::DiagnosticSeverity::WARNING)
    );
    session.edit(&service, 8, good).await;
    let mut cleared = batch(&server).await;
    assert_eq!(cleared.len(), 2);
    assert!(server.publish(cleared.remove(&service).unwrap()).await);
    assert_eq!(session.receive(Some(8), false).await, service);
}

#[tokio::test]
async fn late_clear_error_and_close_cannot_replace_reopened_history() {
    for (old_error, closing) in [(false, false), (true, false), (false, true)] {
        let (mut session, files) = Session::new(2).await;
        let [a, b] = files.as_slice() else {
            unreachable!()
        };
        let server = session.service.inner().clone();
        let _paused = server.diagnostics.analysis.lock().await;
        let old = if old_error { BAD } else { GOOD };
        let new = if old_error { GOOD } else { BAD };
        session.open(a, 1, GOOD).await;
        session.open(b, 1, new).await;
        for p in batch(&server).await.into_values() {
            let uri = p.uri.clone();
            assert!(server.publish(p).await);
            assert_eq!(session.receive(Some(1), uri == *b && !old_error).await, uri);
        }
        session.edit(a, 2, BAD).await;
        let version = if closing { 1 } else { 2 };
        if closing {
            session.close(b).await;
        } else {
            session.edit(b, version, old).await;
        }
        let mut earlier = batch(&server).await;
        let delayed = earlier.remove(b).unwrap();
        assert_eq!(delayed.report.diagnostics.len(), usize::from(old_error));
        assert_eq!(delayed.report.revision.is_none(), closing);
        assert!(server.publish(earlier.remove(a).unwrap()).await);
        assert_eq!(&session.receive(Some(2), true).await, a);

        if !closing {
            session.close(b).await;
        }
        session.open(b, version, new).await;
        let current = batch(&server).await.remove(b).unwrap();
        assert_ne!(current.report.revision, delayed.report.revision);
        assert!(server.publish(current).await);
        assert_eq!(&session.receive(Some(version), !old_error).await, b);
        assert!(!server.publish(delayed).await);
        session.empty();

        session
            .send("textDocument/didSave", json!({"textDocument":{"uri":b}}))
            .await;
        let duplicate = batch(&server).await.remove(b).unwrap();
        assert_eq!(
            server.diagnostics.published.lock().await[b],
            duplicate.report
        );
        assert!(server.publish(duplicate).await);
        session.empty();
        session.edit(b, version + 1, old).await;
        assert!(
            server
                .publish(batch(&server).await.remove(b).unwrap())
                .await
        );
        assert_eq!(&session.receive(Some(version + 1), old_error).await, b);
        server.shutdown().await.unwrap();
    }
}

#[tokio::test]
async fn dependency_and_save_invalidate_unsent_results_for_the_same_revision() {
    let (mut session, files) = Session::new(2).await;
    let [a, b] = files.as_slice() else {
        unreachable!()
    };
    let server = session.service.inner().clone();
    let _paused = server.diagnostics.analysis.lock().await;
    let main = "import { GreetingService } from './greeting-service.nx';
class App {
  constructor(private greeting: GreetingService) {}
  run() {
    let value = this.greeting.text();
    return this.greeting.choose(1, value);
  }
}";
    let source = r#"class GreetingService {
  text() { return "Hello"; }
  choose(id: int, other: string): string { return other; }
}"#;
    let file = uri_to_path(b).unwrap();
    let dep = file.with_file_name("greeting-service.nx");
    fs::write(&file, main).unwrap();
    fs::write(&dep, source).unwrap();
    session.open(a, 1, GOOD).await;
    session.open(b, 1, main).await;
    let mut initial = batch(&server).await;
    let first = initial.remove(b).unwrap();
    let revision = first.report.revision;
    assert!(server.publish(first).await);
    assert_eq!(&session.receive(Some(1), false).await, b);
    let watched = json!({"changes":[{"uri":path_to_uri(&dep).unwrap(),"type":2}]});
    for (index, error) in [true, false].into_iter().enumerate() {
        let version = index as i32 + 2;
        session.edit(a, version, BAD).await;
        fs::write(
            &dep,
            if error {
                source.replace("choose", "other")
            } else {
                source.into()
            },
        )
        .unwrap();
        session
            .send("workspace/didChangeWatchedFiles", watched.clone())
            .await;
        let mut results = batch(&server).await;
        let delayed = results.remove(b).unwrap();
        assert_eq!(delayed.report.revision, revision);
        assert_eq!(delayed.report.diagnostics.len(), usize::from(error));
        assert!(server.publish(results.remove(a).unwrap()).await);
        assert_eq!(&session.receive(Some(version), true).await, a);

        if error {
            fs::write(&dep, source).unwrap();
            session
                .send("workspace/didChangeWatchedFiles", watched.clone())
                .await;
        } else {
            session
                .send(
                    "textDocument/didSave",
                    json!({"textDocument":{"uri":b,"text":main}}),
                )
                .await;
        }
        assert!(!server.publish(delayed).await);
        session.empty();
        if error {
            // The result returned to the previously published clear. The
            // discarded error must not make that clear appear necessary.
            assert!(
                server
                    .publish(batch(&server).await.remove(b).unwrap())
                    .await
            );
            session.empty();
            fs::write(&dep, source.replace("choose", "other")).unwrap();
            session
                .send("workspace/didChangeWatchedFiles", watched.clone())
                .await;
        }
        let current = batch(&server).await.remove(b).unwrap();
        assert_eq!(current.report.revision, revision);
        assert_eq!(current.report.diagnostics.len(), usize::from(error));
        if error {
            assert_eq!(current.report.diagnostics[0].range.start.line, 5);
        }
        assert!(server.publish(current).await);
        let params = session.socket.next().now_or_never().unwrap().unwrap();
        let params = params.params().unwrap();
        assert_eq!(params["uri"], b.as_str());
        assert_eq!(params["version"], 1);
        assert_eq!(
            params["diagnostics"].as_array().unwrap().len(),
            usize::from(error)
        );
    }
    server.shutdown().await.unwrap();
}

#[tokio::test]
async fn invalid_identity_and_failed_send_do_not_enter_history() {
    let (mut session, files) = Session::new(1).await;
    let uri = &files[0];
    let server = session.service.inner().clone();
    let _paused = server.diagnostics.analysis.lock().await;
    session.open(uri, 1, GOOD).await;
    let mut wrong = batch(&server).await.remove(uri).unwrap();
    wrong.report.revision.as_mut().unwrap().opened += 1;
    assert!(!server.publish(wrong).await);
    session.empty();
    drop(session.socket);
    assert!(
        !server
            .publish(batch(&server).await.remove(uri).unwrap())
            .await
    );
    assert!(server.diagnostics.published.lock().await.is_empty());
    server.shutdown().await.unwrap();
}
