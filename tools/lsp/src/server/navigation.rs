use super::*;
use crate::protocol::{Answer, Kind, Symbol};
use tower_lsp::lsp_types::*;

fn offset(text: &str, pos: Position) -> Option<usize> {
    let mut start = 0;
    for _ in 0..pos.line {
        start += text.get(start..)?.find('\n')? + 1
    }
    let line = text.get(start..)?.split('\n').next()?;
    let mut chars = 0;
    for (i, ch) in line.char_indices() {
        if chars == pos.character {
            return Some(start + i);
        }
        chars += ch.len_utf16() as u32;
    }
    (chars == pos.character).then_some(start + line.len())
}

impl Backend {
    pub(super) async fn query(
        &self,
        params: TextDocumentPositionParams,
        kind: Query,
    ) -> tower_lsp::jsonrpc::Result<Option<Answer>> {
        let uri = params.text_document.uri;
        let Some(file) = uri_to_path(&uri) else {
            return Ok(None);
        };
        let caller = Arc::new(());
        let (snapshot, buffers) = self.snapshot(&caller).await;
        tokio::task::spawn_blocking(move || {
            let Some(text) = buffers.get(&uri).map(|doc| &doc.text) else {
                return Ok(None);
            };
            let Some(offset) = offset(text, params.position) else {
                return Ok(None);
            };
            let cursor = text[..offset].chars().count();
            let bin = shared::analyzer().map_err(shared::rpc_error)?;
            shared::query(&bin, &file, &buffers, cursor, kind, &snapshot).map_err(shared::rpc_error)
        })
        .await
        .map_err(|_| tower_lsp::jsonrpc::Error::internal_error())?
    }
}

pub(super) fn completion(answer: Answer, pos: Position) -> Option<CompletionResponse> {
    let mut items: Vec<CompletionItem> = vec![];
    for s in answer.symbols {
        let kind = match s.kind {
            Kind::Field => CompletionItemKind::FIELD,
            Kind::Method => CompletionItemKind::METHOD,
            Kind::Variable => CompletionItemKind::VARIABLE,
            Kind::Type => CompletionItemKind::CLASS,
            Kind::Decorator => CompletionItemKind::FUNCTION,
            Kind::Path if s.name.ends_with('/') => CompletionItemKind::FOLDER,
            Kind::Path => CompletionItemKind::FILE,
        };
        let text_edit = (s.kind == Kind::Path).then(|| {
            CompletionTextEdit::Edit(TextEdit {
                range: Range::new(
                    Position::new(
                        pos.line,
                        pos.character.saturating_sub(answer.replace as u32),
                    ),
                    pos,
                ),
                new_text: s.name.clone(),
            })
        });
        let item = CompletionItem {
            label: s.name,
            detail: Some(s.detail),
            kind: Some(kind),
            text_edit,
            ..Default::default()
        };
        if let Some(old) = items.iter_mut().find(|v| v.label == item.label) {
            *old = item
        } else {
            items.push(item)
        }
    }
    (!items.is_empty()).then_some(CompletionResponse::Array(items))
}

pub(super) fn location(s: Symbol, buffers: &Buffers) -> Option<Location> {
    let (path, span) = s.target?;
    let line = span.line.checked_sub(1)?;
    let uri = path_to_uri(&path)?;
    let disk;
    let text = if let Some(doc) = buffers.get(&uri) {
        doc.text.as_ref()
    } else {
        disk = std::fs::read_to_string(&path).ok()?;
        &disk
    };
    let text = text.lines().nth(line as usize)?;
    let col = text
        .chars()
        .take(span.column.saturating_sub(1) as usize)
        .map(char::len_utf16)
        .sum::<usize>() as u32;
    let start = Position::new(line, col);
    let end = Position::new(line, col + s.name.encode_utf16().count() as u32);
    Some(Location::new(uri, Range::new(start, end)))
}

pub(super) fn signature(answer: Answer) -> Option<SignatureHelp> {
    let signatures: Vec<_> = answer
        .symbols
        .into_iter()
        .map(|s| SignatureInformation {
            label: s.detail,
            documentation: None,
            parameters: Some(
                s.parameters
                    .into_iter()
                    .map(|p| ParameterInformation {
                        label: ParameterLabel::Simple(p),
                        documentation: None,
                    })
                    .collect(),
            ),
            active_parameter: None,
        })
        .collect();
    if signatures.is_empty() {
        return None;
    }
    let selected = signatures.iter().position(|s| {
        s.parameters
            .as_ref()
            .is_some_and(|p| p.len() > answer.argument)
    });
    Some(SignatureHelp {
        signatures,
        active_signature: Some(selected.unwrap_or(0) as u32),
        active_parameter: selected.map(|_| answer.argument as u32),
    })
}

#[test]
fn offset_rejects_half_a_surrogate_pair() {
    let text = "a\n𠮷b";
    assert_eq!(offset(text, Position::new(1, 1)), None);
    assert_eq!(offset(text, Position::new(1, 2)), Some(6));
}
