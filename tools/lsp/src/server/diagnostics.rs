//! Reconcile the complete set of open projects and suites. A partial result
//! must never clear diagnostics owned by another entry point.
use super::*;
use std::collections::HashSet;
use std::sync::atomic::{AtomicU64, Ordering};
use std::task::Poll;
use std::time::Duration;
use tokio::sync::Mutex;
use tower_lsp::jsonrpc::Request;
use tower_lsp::lsp_types::{
    Diagnostic, PublishDiagnosticsParams,
    notification::{Notification, PublishDiagnostics},
};
use tower_service::Service;

type Results = HashMap<Url, Vec<Diagnostic>>;

#[derive(Debug, PartialEq)]
struct Report {
    revision: Option<Revision>,
    diagnostics: Vec<Diagnostic>,
}

struct Publication {
    generation: u64,
    uri: Url,
    report: Report,
}

#[derive(Default)]
pub(super) struct Diagnostics {
    pub(super) generation: AtomicU64,
    #[cfg(unix)]
    pub(super) workers: shared::daemon::Pool,
    analysis: Mutex<()>,
    published: Mutex<HashMap<Url, Report>>,
}

fn collect(buffers: &Buffers, roots: &[PathBuf], snapshot: &shared::SnapshotId) -> Results {
    if let Some(bin) = shared::analyzer() {
        return shared::diagnostics(&bin, buffers, snapshot);
    }
    let mut mains = HashSet::new();
    let mut reports = vec![];
    let mut overlays = HashMap::new();
    let mut result = Results::new();
    for (uri, doc) in buffers {
        let source = doc.text.as_ref();
        let Some(path) = uri_to_path(uri) else {
            continue;
        };
        result.entry(uri.clone()).or_default();
        let dirty = std::fs::read_to_string(&path).as_deref().ok() != Some(source);
        if dirty {
            overlays.insert(path.clone(), analyze_source_text(&path, source));
        }
        if naxus_syntax::manifest::test_path(&path) {
            if !dirty {
                reports.extend(crate::analyze::analyze_suite(&path))
            }
            continue;
        }
        let project = path
            .parent()
            .map_or(Ok(None), naxus_syntax::manifest::Project::discover)
            .and_then(|p| p.map(|p| p.main()).transpose());
        match project {
            Err(e) => reports.push(ProjectDiagnostic::opaque(&path, e)),
            Ok(main) => match main.or_else(|| resolve_main_nx(&path, roots)) {
                Some(main) => {
                    mains.insert(main);
                }
                None if !dirty => reports.extend(analyze_source_text(&path, source)),
                _ => {}
            },
        }
    }
    for main in mains {
        reports.extend(analyze_project(&main))
    }
    reports.retain(|d| !overlays.contains_key(&d.file));
    for d in reports.into_iter().chain(overlays.into_values().flatten()) {
        if let Some(uri) = path_to_uri(&d.file) {
            let diag = match buffers.get(&uri) {
                Some(doc) => crate::analyze::to_lsp_for_source(&d, &doc.text),
                None => crate::analyze::to_lsp_diagnostic(&d),
            };
            let values = result.entry(uri).or_default();
            if !values.contains(&diag) {
                values.push(diag)
            }
        }
    }
    result
}

impl Backend {
    // Edits, invalidation and snapshot capture are ordered by the same lock.
    // The blocking analyzers can still observe cancellation without taking it.
    pub(super) async fn update(&self, typing: bool, edit: impl FnOnce(&mut Buffers, u64)) {
        let mut buffers = self.open_buffers.write().await;
        let generation = self.diagnostics.generation.fetch_add(1, Ordering::SeqCst) + 1;
        edit(&mut buffers, generation);
        drop(buffers);

        let server = self.clone();
        tokio::spawn(async move {
            if typing {
                tokio::time::sleep(Duration::from_millis(120)).await;
            }
            let batch = {
                let _analysis = server.diagnostics.analysis.lock().await;
                server.analyze(generation).await
            };
            if let Some(batch) = batch {
                for notification in batch {
                    if !server.publish(notification).await {
                        break;
                    }
                }
            }
        });
    }

    pub(super) async fn invalidate(&self) {
        let _buffers = self.open_buffers.write().await;
        self.diagnostics.generation.fetch_add(1, Ordering::SeqCst);
    }

    pub(super) async fn snapshot(&self, caller: &Arc<()>) -> (shared::SnapshotId, Buffers) {
        let buffers = self.open_buffers.read().await;
        (
            shared::SnapshotId::capture(&self.diagnostics, caller),
            buffers.clone(),
        )
    }

    async fn analyze(&self, generation: u64) -> Option<Vec<Publication>> {
        let stale = || self.diagnostics.generation.load(Ordering::SeqCst) != generation;
        if stale() {
            return None;
        }
        let caller = Arc::new(());
        let (snapshot, buffers) = self.snapshot(&caller).await;
        if snapshot.generation != generation {
            return None;
        }
        let roots = self.workspaces.read().await.clone();
        let (mut results, buffers) =
            tokio::task::spawn_blocking(move || (collect(&buffers, &roots, &snapshot), buffers))
                .await
                .ok()?;

        // Include clears for previously reported files (also disk dependencies)
        // which no longer occur in the complete result. Never retire them here.
        let published = self.diagnostics.published.lock().await;
        if stale() {
            return None;
        }
        for uri in published.keys() {
            results.entry(uri.clone()).or_default();
        }
        drop(published);
        let mut batch = Vec::with_capacity(results.len());
        for (uri, diagnostics) in results {
            let revision = buffers.get(&uri).map(|doc| doc.revision);
            let report = Report {
                revision,
                diagnostics,
            };
            batch.push(Publication {
                generation,
                uri,
                report,
            });
        }
        Some(batch)
    }

    // A stale generation invalidates the entire remainder of its batch.
    async fn publish(&self, notification: Publication) -> bool {
        let Publication {
            generation,
            uri,
            report,
        } = notification;
        let mut published = self.diagnostics.published.lock().await;
        if self.diagnostics.generation.load(Ordering::SeqCst) != generation {
            return false;
        }
        if published.get(&uri) == Some(&report) {
            return true;
        }
        let params = PublishDiagnosticsParams::new(
            uri.clone(),
            report.diagnostics.clone(),
            report.revision.map(|r| r.version),
        );
        let request = Request::build(PublishDiagnostics::METHOD)
            .params(serde_json::to_value(params).expect("serializable diagnostic"))
            .finish();
        let mut client = self.client.clone();
        if std::future::poll_fn(|cx| client.poll_ready(cx))
            .await
            .is_err()
        {
            return false;
        }
        let buffers = self.open_buffers.read().await;
        if self.diagnostics.generation.load(Ordering::SeqCst) != generation
            || buffers.get(&uri).map(|doc| doc.revision) != report.revision
        {
            return false;
        }

        // tower-lsp 0.20 enqueues on the first poll using a fresh sender.
        // Only flushing may block. Allow edits during that wait, but keep
        // publications ordered until the send result is known. The convenience
        // publish_diagnostics API hides transport errors.
        let mut send = client.call(request);
        let queued = futures_util::poll!(&mut send);
        drop(buffers);
        let sent = match queued {
            Poll::Ready(result) => result,
            Poll::Pending => send.await,
        };
        if sent.is_err() {
            return false;
        }
        if report.revision.is_none() && report.diagnostics.is_empty() {
            published.remove(&uri);
        } else {
            published.insert(uri, report);
        }
        true
    }
}

#[cfg(test)]
#[path = "diagnostics.test.rs"]
mod tests;
