//! Token coordinates refer to the actual editor buffer. Keep the valid
//! prefix when the final token (typically an import string) is incomplete.
use crate::{
    ast::SourceSpan,
    lexer::{Lexer, Token},
};
use std::ops::Range;

pub(super) struct Word<'a> {
    pub text: &'a str,
    pub bytes: Range<usize>,
    pub span: SourceSpan,
    pub string: bool,
}

pub(super) fn words(source: &str) -> Vec<Word<'_>> {
    let mut result = vec![];
    let mut offset = 0;
    let mut line = 1;
    let mut column = 1;
    let _ = Lexer::new(source).tokenize_observed(|t, end| {
        while offset < source.len() && (line, column) < (t.span.line, t.span.col) {
            let c = source[offset..].chars().next().unwrap();
            if c == '\n' {
                line += 1;
                column = 1;
            } else {
                column += 1;
            }
            offset += c.len_utf8();
        }
        if offset <= end {
            result.push(Word {
                text: &source[offset..end],
                bytes: offset..end,
                span: t.span.into(),
                string: matches!(t.token, Token::StringLiteral(_)),
            })
        }
    });
    result
}

pub(super) fn at_span(tokens: &[Word], span: SourceSpan) -> Option<usize> {
    tokens
        .iter()
        .position(|w| (w.span.line, w.span.column) == (span.line, span.column))
}

pub(super) fn scope_end(tokens: &[Word], open: usize) -> usize {
    let mut depth = 0usize;
    for (i, t) in tokens.iter().enumerate().skip(open) {
        match t.text {
            "{" => depth += 1,
            "}" if depth <= 1 => return i,
            "}" => depth -= 1,
            _ => {}
        }
    }
    tokens.len()
}

/// Find the nearest unclosed call, ignoring nested calls, collections and literals.
pub(super) fn call(tokens: &[Word], cursor: usize) -> Option<(usize, usize)> {
    let mut depth = 0;
    let mut argument = 0;
    for (i, t) in tokens.iter().enumerate().rev() {
        if t.bytes.start >= cursor {
            continue;
        }
        match t.text {
            ")" | "]" | "}" => depth += 1,
            "(" if depth == 0 => return Some((i.checked_sub(1)?, argument)),
            "(" | "[" | "{" if depth > 0 => depth -= 1,
            "{" | ";" if depth == 0 => break,
            "," if depth == 0 => argument += 1,
            _ => {}
        }
    }
    None
}
