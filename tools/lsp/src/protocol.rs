//! Data returned by the SDK editor protocol and LSP position conversion.
use std::path::{Path, PathBuf};
use tower_lsp::lsp_types::{Diagnostic, DiagnosticSeverity, Position, Range, Url};

#[derive(Debug, Clone)]
pub struct ProjectDiagnostic {
    pub file: PathBuf,
    pub severity: DiagnosticSeverity,
    pub line: Option<u32>,
    pub column: Option<u32>,
    pub length: Option<u32>,
    pub message: String,
}

impl ProjectDiagnostic {
    pub(crate) fn opaque(path: &Path, message: String) -> Self {
        Self {
            file: path.to_path_buf(),
            severity: DiagnosticSeverity::ERROR,
            line: None,
            column: None,
            length: None,
            message,
        }
    }
}

pub fn to_lsp_diagnostic(d: &ProjectDiagnostic) -> Diagnostic {
    let source = std::fs::read_to_string(&d.file).unwrap_or_default();
    to_lsp_for_source(d, &source)
}

pub(crate) fn to_lsp_for_source(d: &ProjectDiagnostic, source: &str) -> Diagnostic {
    Diagnostic {
        range: project_range(d, source),
        severity: Some(d.severity),
        code: None,
        code_description: None,
        source: Some("naxus".to_string()),
        message: d.message.clone(),
        related_information: None,
        tags: None,
        data: None,
    }
}

fn project_range(d: &ProjectDiagnostic, text: &str) -> Range {
    let line = d.line.unwrap_or(1).saturating_sub(1);
    let scalar = d.column.unwrap_or(1).saturating_sub(1) as usize;
    let source = text.lines().nth(line as usize).unwrap_or("");
    let col = source
        .chars()
        .take(scalar)
        .map(char::len_utf16)
        .sum::<usize>() as u32;
    let mut end = Position::new(line, col);
    if let Some(length) = d.length {
        // The compiler counts Unicode scalars in the exact overlay, including CRLF.
        for ch in text
            .split_inclusive('\n')
            .skip(line as usize)
            .flat_map(str::chars)
            .skip(scalar)
            .take(length as usize)
        {
            match ch {
                '\n' => end = Position::new(end.line + 1, 0),
                '\r' => (),
                _ => end.character += ch.len_utf16() as u32,
            }
        }
    } else {
        end.character += source.chars().nth(scalar).map_or(1, char::len_utf16) as u32;
    }
    Range {
        start: Position {
            line,
            character: col,
        },
        end,
    }
}

pub fn path_to_uri(path: &Path) -> Option<Url> {
    Url::from_file_path(path).ok()
}

pub fn uri_to_path(uri: &Url) -> Option<PathBuf> {
    uri.to_file_path().ok()
}

#[derive(Clone, Copy)]
pub enum Query {
    Complete,
    Inspect,
    Call,
}

#[derive(PartialEq)]
pub enum Kind {
    Type,
    Method,
    Field,
    Variable,
    Path,
    Decorator,
}

pub struct SourceSpan {
    pub line: u32,
    pub column: u32,
}

pub struct Symbol {
    pub name: String,
    pub kind: Kind,
    pub detail: String,
    pub parameters: Vec<String>,
    pub target: Option<(PathBuf, SourceSpan)>,
}

#[derive(Default)]
pub struct Answer {
    pub argument: usize,
    pub replace: usize,
    pub symbols: Vec<Symbol>,
}

#[test]
fn imported_diagnostic_preserves_severity_and_scalar_width() {
    let mut issue = ProjectDiagnostic::opaque(Path::new("/tmp/lib.nx"), "warning".into());
    issue.severity = DiagnosticSeverity::WARNING;
    issue.line = Some(2);
    issue.column = Some(3);
    let diag = to_lsp_for_source(&issue, "header\n𠮷a𠮷");
    assert_eq!(diag.severity, Some(DiagnosticSeverity::WARNING));
    assert_eq!(
        diag.range,
        Range::new(Position::new(1, 3), Position::new(1, 5))
    );
}
