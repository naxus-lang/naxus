//! Reconcile the complete set of open projects and suites. A partial result
//! must never clear diagnostics owned by another entry point.
use super::*;
#[cfg(test)]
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
        let (mut results, buffers) = tokio::task::spawn_blocking(move || {
            (shared::diagnostics(&buffers, &snapshot), buffers)
        })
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
