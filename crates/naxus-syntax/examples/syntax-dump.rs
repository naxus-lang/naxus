//! Independent oracle for compiler-mini/self. A syntax error is data, an unsupported
//! projection exits with 2, and I/O or process failures must fail the test harness.
#[path = "syntax_dump/mod.rs"]
mod dump;

use naxus_syntax::{
    lexer::{Lexer, Token},
    parser::Parser,
};
use std::fmt::Write;

fn main() -> std::io::Result<()> {
    let src = std::fs::read_to_string("input.nx")?;
    let mode = std::env::args().nth(1);
    if mode.as_deref() == Some("--bench") {
        let start = std::time::Instant::now();
        for _ in 0..100 {
            std::hint::black_box(
                naxus_syntax::parse_source_file(std::hint::black_box(&src)).unwrap(),
            );
        }
        println!("{}", start.elapsed().as_nanos());
        return Ok(());
    }
    if let Err(feature) = compare(&src, mode.as_deref() == Some("--tokens-only")) {
        eprintln!("unsupported: {feature}");
        std::process::exit(2);
    }
    Ok(())
}

fn compare(src: &str, tokens_only: bool) -> Result<(), &'static str> {
    let mut starts = vec![0];
    for (i, c) in src.chars().enumerate() {
        if c == '\n' {
            starts.push(i + 1);
        }
    }
    let offset = |line: usize, col: usize| starts[line - 1] + col - 1;
    let mut out = String::new();
    let (mut byte, mut end) = (0, 0);
    let mut unsupported = None;
    let observed = Lexer::new(src).tokenize_observed(|t, b| {
        end += src[byte..b].chars().count();
        byte = b;
        match token_name(&t.token) {
            Ok(kind) => writeln!(out, "{kind} {} {end}", offset(t.span.line, t.span.col)).unwrap(),
            Err(feature) => unsupported = Some(feature),
        }
    });
    let (_, eof) = match observed {
        Err((pos, _)) => {
            println!("lex {}", offset(pos.line, pos.col));
            return Ok(());
        }
        Ok(pair) => pair,
    };
    if let Some(feature) = unsupported {
        return Err(feature);
    }
    let n = offset(eof.line, eof.col);
    println!("{out}Eof {n} {n}");
    if tokens_only {
        return Ok(());
    }
    println!("AST");
    let mut parser = Parser::new(src).expect("input already tokenized");
    match parser.parse_source_file() {
        Err(e) => println!("parse {}", offset(e.line, e.column)),
        Ok(file) => dump::file(&file)?,
    }
    Ok(())
}

fn token_name(tok: &Token) -> Result<String, &'static str> {
    Ok(match tok {
        // Preserve contextual keywords as distinct spellings in this projection.
        Token::Ident(word) => match word.as_str() {
            "enum" => "Enum",
            "object" => "Object",
            "match" => "Match",
            "throw" => "Throw",
            _ => "Identifier",
        }
        .into(),
        Token::Int(_) => "Integer".into(),
        Token::StringLiteral(_) => "StringLiteral".into(),
        Token::Number(_) => "Number".into(),
        Token::Unsigned(_) | Token::Decimal(_) => return Err("numeric literal"),
        Token::Op(op) => match op.as_str() {
            "+" => "Plus",
            "-" => "Minus",
            "*" => "Star",
            "/" => "Slash",
            "%" => "Percent",
            "=" => "Equal",
            "==" => "Eq",
            "!=" => "Ne",
            "<" => "Lt",
            ">" => "Gt",
            "<=" => "Le",
            ">=" => "Ge",
            "=>" => "Arrow",
            _ => return Err("operator"),
        }
        .into(),
        tok => format!("{tok:?}"),
    })
}
