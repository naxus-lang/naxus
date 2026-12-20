use crate::driver;
use naxus_syntax::{Program, parse_source_file};
use std::io::{self, Write};

pub(super) fn run() {
    eprintln!("REPL は未実装です。`naxus compile examples/main.nx` を使ってください。");
    loop {
        print!("?> ");
        io::stdout().flush().expect("stdout");
        let mut line = String::new();
        if !matches!(io::stdin().read_line(&mut line), Ok(n) if n > 0) {
            break;
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if matches!(trimmed, "quit" | "exit") {
            break;
        }
        let wrapped = format!("class App {{ run() {{ return {trimmed}; }} }}");
        let prog = match parse_source_file(&wrapped) {
            Ok(f) => match f.decl {
                naxus_syntax::ast::FileDecl::Class(c) => Program {
                    items: vec![naxus_syntax::ast::TopLevel::Class(c)],
                    module_exports: vec![],
                    resources: Default::default(),
                    direct_imports: Default::default(),
                    imported_module_bindings: std::collections::HashSet::new(),
                },
                _ => {
                    eprintln!("!> REPL は class App のみです");
                    continue;
                }
            },
            Err((_, err)) => {
                eprintln!("!> {err}");
                continue;
            }
        };
        match driver::emit_program(prog, |_| {}) {
            Ok(ir) => print!("{ir}"),
            Err(err) => eprintln!("!> {err}"),
        }
    }
}
