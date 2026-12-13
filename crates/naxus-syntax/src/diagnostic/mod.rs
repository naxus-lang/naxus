//! 構造化診断（コンパイラ・将来の LSP 共有）。

use std::fmt;
use std::path::PathBuf;

use crate::ast::SourceSpan;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DiagnosticSeverity {
    Error,
    Warning,
}

#[derive(Debug, Clone)]
pub struct Diagnostic {
    pub message: String,
    pub severity: DiagnosticSeverity,
    pub file: Option<PathBuf>,
    pub line: Option<u32>,
    pub column: Option<u32>,
}

impl Diagnostic {
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            severity: DiagnosticSeverity::Error,
            file: None,
            line: None,
            column: None,
        }
    }

    pub fn warning(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            severity: DiagnosticSeverity::Warning,
            file: None,
            line: None,
            column: None,
        }
    }

    pub fn at(mut self, span: SourceSpan) -> Self {
        self.line = Some(span.line);
        self.column = Some(span.column);
        self
    }

    pub fn in_file(mut self, path: impl Into<PathBuf>) -> Self {
        self.file = Some(path.into());
        self
    }
}

impl fmt::Display for Diagnostic {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        if let Some(path) = &self.file {
            write!(f, "{}:", path.display())?;
            if let Some(line) = self.line {
                write!(f, "{line}")?;
                if let Some(col) = self.column {
                    write!(f, ":{col}")?;
                }
            }
            write!(f, " ")?;
        } else if let Some(line) = self.line {
            write!(f, "{line}: ")?;
        }
        let prefix = match self.severity {
            DiagnosticSeverity::Error => "!>",
            DiagnosticSeverity::Warning => ">?",
        };
        write!(f, "{prefix} {}", self.message)
    }
}
