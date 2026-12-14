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

impl Diagnostic {
    pub(crate) fn located(
        mut self,
        class: &crate::ast::ClassDecl,
        span: Option<SourceSpan>,
    ) -> Self {
        if self.file.is_none() {
            self.file = class.source.clone();
        }
        if let Some(s) = span.filter(|_| self.line.is_none()) {
            self = self.at(s);
        }
        self
    }

    // The old load/resolve API carries an optional location as a prefix.
    pub fn from_loader(message: String) -> Self {
        let Some((file, rest)) = message.split_once(".nx:") else {
            return Self::new(message);
        };
        let mut rest = rest.trim_start();
        let mut number = || {
            let (n, tail) = rest.split_once(':')?;
            let n = n.parse().ok()?;
            rest = tail.trim_start();
            Some(n)
        };
        let line = number();
        let column = line.and_then(|_| number());
        let mut diag = Self::new(rest).in_file(format!("{file}.nx"));
        diag.line = line;
        diag.column = column;
        diag
    }
}

impl crate::ast::ClassDecl {
    pub(crate) fn locate(&self, span: Option<SourceSpan>, message: String) -> String {
        match (&self.source, span) {
            (Some(path), Some(s)) => {
                format!("{}:{}:{}: {message}", path.display(), s.line, s.column)
            }
            _ => message,
        }
    }
}

/// Single frontend used by check, compile and the language server.
pub fn analyze_file(
    path: &std::path::Path,
    warn: impl FnMut(&Diagnostic),
) -> Result<(crate::Program, crate::di::ResolvedDi), Diagnostic> {
    analyze_file_with_phases(path, warn, |_| {})
}

/// Report the start of each phase without putting clocks or CLI output in the LSP.
pub fn analyze_file_with_phases(
    path: &std::path::Path,
    warn: impl FnMut(&Diagnostic),
    mut begin: impl FnMut(&'static str),
) -> Result<(crate::Program, crate::di::ResolvedDi), Diagnostic> {
    begin("load");
    let program = crate::load_program(path).map_err(Diagnostic::from_loader)?;
    analyze_program(program, warn, begin)
}

/// Shared continuation for callers supplying their own source loader.
pub fn analyze_program(
    program: crate::Program,
    mut warn: impl FnMut(&Diagnostic),
    mut begin: impl FnMut(&'static str),
) -> Result<(crate::Program, crate::di::ResolvedDi), Diagnostic> {
    begin("resolve");
    let mut di = crate::resolve(&program).map_err(Diagnostic::from_loader)?;
    for warning in &di.warnings {
        warn(warning);
    }
    begin("check");
    crate::check(&mut di)?;
    Ok((program, di))
}
