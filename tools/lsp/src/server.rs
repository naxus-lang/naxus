//! Language server for Naxus. Queries use the shared compiler front end.
mod diagnostics;
mod navigation;
mod shared;
use crate::protocol::{ProjectDiagnostic, Query, path_to_uri, uri_to_path};
use tower_lsp::lsp_types::{
    GotoDefinitionParams, GotoDefinitionResponse, Hover, HoverContents, HoverParams, MarkedString,
    SignatureHelp, SignatureHelpOptions, SignatureHelpParams,
};

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Arc;

use tokio::sync::RwLock;
use tower_lsp::lsp_types::{
    CompletionOptions, CompletionParams, CompletionResponse, DidChangeTextDocumentParams,
    DidCloseTextDocumentParams, DidOpenTextDocumentParams, DidSaveTextDocumentParams,
    InitializeParams, InitializeResult, ServerCapabilities, TextDocumentSyncCapability,
    TextDocumentSyncKind, Url,
};
use tower_lsp::{Client, LanguageServer, LspService, Server};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Revision {
    // The generation of didOpen is unique even if the client reuses its version.
    opened: u64,
    version: i32,
}

#[derive(Clone)]
struct Document {
    revision: Revision,
    text: Arc<str>,
}

type Buffers = HashMap<Url, Document>;

#[derive(Clone)]
pub struct Backend {
    diagnostics: Arc<diagnostics::Diagnostics>,
    client: Client,
    open_buffers: Arc<RwLock<Buffers>>,
}

impl Backend {
    fn new(client: Client) -> Self {
        Self {
            client,
            diagnostics: Default::default(),
            open_buffers: Arc::new(RwLock::new(HashMap::new())),
        }
    }
}

#[tower_lsp::async_trait]
impl LanguageServer for Backend {
    async fn initialize(
        &self,
        _: InitializeParams,
    ) -> tower_lsp::jsonrpc::Result<InitializeResult> {
        shared::analyzer().map_err(shared::rpc_error)?;
        Ok(InitializeResult {
            capabilities: ServerCapabilities {
                definition_provider: Some(tower_lsp::lsp_types::OneOf::Left(true)),
                hover_provider: Some(true.into()),
                signature_help_provider: Some(SignatureHelpOptions {
                    trigger_characters: Some(vec!["(".into(), ",".into()]),
                    ..Default::default()
                }),
                completion_provider: Some(CompletionOptions {
                    trigger_characters: Some(vec![
                        '"'.to_string(),
                        ".".into(),
                        ":".into(),
                        "/".into(),
                        "@".into(),
                        "'".into(),
                    ]),
                    ..Default::default()
                }),
                text_document_sync: Some(TextDocumentSyncCapability::Kind(
                    TextDocumentSyncKind::FULL,
                )),
                ..ServerCapabilities::default()
            },
            server_info: Some(tower_lsp::lsp_types::ServerInfo {
                name: "naxus-lsp".to_string(),
                version: Some(crate::VERSION.to_string()),
            }),
        })
    }

    async fn did_change_watched_files(
        &self,
        params: tower_lsp::lsp_types::DidChangeWatchedFilesParams,
    ) {
        if params.changes.iter().any(|c| {
            let path = c.uri.path();
            path.ends_with("/naxus.toml")
                || path.ends_with("/naxus.workspace.toml")
                || path.ends_with("/naxus.lock")
                || path.ends_with(".nx")
                || path.ends_with(".nxi")
        }) {
            self.update(true, |_, _| {}).await;
        }
    }
    async fn completion(
        &self,
        params: CompletionParams,
    ) -> tower_lsp::jsonrpc::Result<Option<CompletionResponse>> {
        let pos = params.text_document_position.position;
        Ok(self
            .query(params.text_document_position, Query::Complete)
            .await?
            .and_then(|a| navigation::completion(a, pos)))
    }
    async fn goto_definition(
        &self,
        params: GotoDefinitionParams,
    ) -> tower_lsp::jsonrpc::Result<Option<GotoDefinitionResponse>> {
        let Some(a) = self
            .query(params.text_document_position_params, Query::Inspect)
            .await?
        else {
            return Ok(None);
        };
        let buffers = self.open_buffers.read().await;
        let locations: Vec<_> = a
            .symbols
            .into_iter()
            .filter_map(|s| navigation::location(s, &buffers))
            .collect();
        Ok((!locations.is_empty()).then_some(GotoDefinitionResponse::Array(locations)))
    }
    async fn hover(&self, params: HoverParams) -> tower_lsp::jsonrpc::Result<Option<Hover>> {
        let Some(a) = self
            .query(params.text_document_position_params, Query::Inspect)
            .await?
        else {
            return Ok(None);
        };
        let values: Vec<_> = a
            .symbols
            .into_iter()
            .map(|s| MarkedString::from_language_code("naxus".into(), s.detail))
            .collect();
        Ok((!values.is_empty()).then_some(Hover {
            contents: HoverContents::Array(values),
            range: None,
        }))
    }
    async fn signature_help(
        &self,
        params: SignatureHelpParams,
    ) -> tower_lsp::jsonrpc::Result<Option<SignatureHelp>> {
        Ok(self
            .query(params.text_document_position_params, Query::Call)
            .await?
            .and_then(navigation::signature))
    }

    async fn initialized(&self, _: tower_lsp::lsp_types::InitializedParams) {}

    async fn shutdown(&self) -> tower_lsp::jsonrpc::Result<()> {
        self.invalidate().await;
        #[cfg(unix)]
        self.diagnostics.workers.stop();
        Ok(())
    }

    async fn did_open(&self, params: DidOpenTextDocumentParams) {
        let item = params.text_document;
        self.update(false, move |buffers, opened| {
            buffers.insert(
                item.uri,
                Document {
                    revision: Revision {
                        opened,
                        version: item.version,
                    },
                    text: item.text.into(),
                },
            );
        })
        .await;
    }

    async fn did_change(&self, params: DidChangeTextDocumentParams) {
        let item = params.text_document;
        if let Some(change) = params.content_changes.into_iter().last() {
            self.update(true, move |buffers, _| {
                if let Some(doc) = buffers.get_mut(&item.uri)
                    && item.version > doc.revision.version
                {
                    doc.revision.version = item.version;
                    doc.text = change.text.into();
                }
            })
            .await;
        }
    }

    async fn did_save(&self, params: DidSaveTextDocumentParams) {
        self.update(false, move |buffers, _| {
            if let Some(text) = params.text
                && let Some(doc) = buffers.get_mut(&params.text_document.uri)
            {
                doc.text = text.into();
            }
        })
        .await;
    }

    async fn did_close(&self, params: DidCloseTextDocumentParams) {
        self.update(false, move |buffers, _| {
            buffers.remove(&params.text_document.uri);
        })
        .await;
    }
}

pub async fn run() {
    let stdin = tokio::io::stdin();
    let stdout = tokio::io::stdout();
    let (service, socket) = LspService::new(Backend::new);
    Server::new(stdin, stdout, socket).serve(service).await;
}
