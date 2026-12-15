//! Test oracle for compiler-mini/self. Keep this independent of the node layout.
use naxus_syntax::{
    ast::{Expr, FileDecl, Stmt},
    lexer::{Lexer, Token},
    parser::Parser,
};
use std::fmt::Write;

fn expr(x: &Expr) {
    match x {
        Expr::Variable { name, .. } => println!("id {name}"),
        Expr::This => println!("this"),
        Expr::Int(n) => println!("int {n}"),
        Expr::Bool(b) => println!("bool {b}"),
        Expr::String(s) => println!("str {s}"),
        Expr::Binary { op, left, right } => {
            expr(left);
            expr(right);
            println!("bin {op}")
        }
        Expr::Field { object, field } => {
            expr(object);
            println!("field {field}")
        }
        Expr::Call { callee, args } => {
            args.iter().for_each(expr);
            println!("call {callee} {}", args.len())
        }
        Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        } => {
            expr(receiver);
            args.iter().for_each(expr);
            println!("invoke {method} {}", args.len())
        }
        _ => panic!("outside M15: {x:?}"),
    }
}

fn main() {
    let src = std::fs::read_to_string("input.nx").unwrap();
    if std::env::args().nth(1).as_deref() == Some("--bench") {
        let start = std::time::Instant::now();
        for _ in 0..100 {
            std::hint::black_box(
                naxus_syntax::parse_source_file(std::hint::black_box(&src)).unwrap(),
            );
        }
        println!("{}", start.elapsed().as_nanos());
        return;
    }
    let mut starts = vec![0];
    for (i, c) in src.chars().enumerate() {
        if c == '\n' {
            starts.push(i + 1)
        }
    }
    let offset = |line: usize, col: usize| starts[line - 1] + col - 1;
    let mut out = String::new();
    let (mut byte, mut end) = (0, 0);
    if let Err((pos, _)) = Lexer::new(&src).tokenize_observed(|t, b| {
        end += src[byte..b].chars().count();
        byte = b;
        let kind = match &t.token {
            Token::Ident(_) => "Identifier".into(),
            Token::Int(_) => "Integer".into(),
            Token::StringLiteral(_) => "StringLiteral".into(),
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
                _ => panic!("outside M15: {op}"),
            }
            .into(),
            tok => format!("{tok:?}"),
        };
        writeln!(out, "{kind} {} {end}", offset(t.span.line, t.span.col)).unwrap();
    }) {
        println!("lex {}", offset(pos.line, pos.col));
        return;
    }
    let n = src.chars().count();
    println!("{out}Eof {n} {n}\nAST");
    let file = match Parser::new(&src).unwrap().parse_source_file() {
        Ok(f) => f,
        Err(e) => {
            println!("parse {}", offset(e.line, e.column));
            return;
        }
    };
    let FileDecl::Class(c) = file.decl else {
        panic!("expected class")
    };
    println!("class {}", c.name);
    for m in c.methods {
        println!("method {}", m.name);
        for p in m.params {
            println!("param {} {}", p.name, p.type_name)
        }
        println!("result {}", m.return_type_name.as_deref().unwrap_or("-"));
        statements(m.body);
        println!("end");
    }
}

fn statements(block: naxus_syntax::ast::Block) {
    for stmt in block.stmts {
        match stmt {
            Stmt::Let {
                name,
                type_ann,
                init,
            } => {
                if let Some(v) = &init {
                    expr(v)
                }
                println!(
                    "let {name} {} {}",
                    type_ann.as_ref().map_or("-", |t| t.name.as_str()),
                    init.is_some() as u8
                );
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                expr(&cond);
                println!("if");
                statements(then_branch);
                if let Some(branch) = else_branch {
                    println!("else");
                    statements(branch);
                }
                println!("endif");
            }
            Stmt::Return(v) => {
                expr(&v);
                println!("return")
            }
            Stmt::Expr(v) => {
                expr(&v);
                println!("stmt")
            }
            _ => panic!("outside M15: {stmt:?}"),
        }
    }
}
