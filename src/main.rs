//! naxus: `.nx` → LLVM IR（`.ll`）。JIT は使わない。

mod codegen;
mod json_ir;

use std::env;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use crate::codegen::{DiStorage, emit_module};
use naxus_syntax::{
    Program, format_di_graph, load_program, parse_source_file, resolve, storage_report,
};

/// 既定: 入力パスを `out/` 以下にミラーした `.ll`（リポジトリ直下に出力しない）
fn default_output_path(input: &Path) -> PathBuf {
    PathBuf::from("out").join(input.with_extension("ll"))
}

fn analyze(input: &Path) -> Result<(Program, naxus_syntax::di::ResolvedDi), String> {
    naxus_syntax::diagnostic::analyze_file(input, |warning| eprintln!("{warning}"))
        .map_err(|e| e.to_string())
}

fn report(result: Result<(), String>) -> ExitCode {
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            if err.contains("!>") {
                eprintln!("{err}");
            } else {
                eprintln!("!> {err}");
            }
            ExitCode::FAILURE
        }
    }
}

fn compile_to_ll(input: &Path, output: &Path, storage: DiStorage) -> Result<(), String> {
    let (program, di) = analyze(input)?;
    if matches!(storage, DiStorage::Stack) {
        let report = storage_report(&di)?;
        if !report.stack_candidate {
            return Err(format!("スタック配置できません: {}", report.stack_note));
        }
    }

    let ir = codegen::emit_checked(&program, &di, storage)?;
    if let Some(parent) = output.parent() {
        fs::create_dir_all(parent).map_err(|_| "出力ディレクトリを作れません".to_string())?;
    }
    fs::write(output, ir).map_err(|_| "出力ファイルを書けません".to_string())?;
    eprintln!("wrote {}", output.display());
    Ok(())
}

fn repl() {
    eprintln!("REPL は未実装です。`naxus compile examples/main.nx` を使ってください。");
    loop {
        print!("?> ");
        io::stdout().flush().expect("stdout");
        let mut line = String::new();
        if io::stdin().read_line(&mut line).is_err() {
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
        match emit_module(&prog, DiStorage::Arena) {
            Ok(ir) => print!("{ir}"),
            Err(err) => eprintln!("!> {err}"),
        }
    }
}

fn graph_main(input: &Path) -> Result<(), ()> {
    let program = load_program(input).map_err(|err| {
        eprintln!("!> {err}");
    })?;
    let di = resolve(&program).map_err(|e| eprintln!("!> {e}"))?;
    let report = storage_report(&di).map_err(|e| eprintln!("!> {e}"))?;
    print!("{}", format_di_graph(&di, &report));
    Ok(())
}

fn print_usage() {
    eprintln!(
        "\
naxus — `.nx` から LLVM IR を出力（コンパイラ本体は LLVM にリンクしない）

使い方:
  naxus compile <main.nx> [-o <output.ll>] [--di-stack]
  naxus check <main.nx>          # IR を生成せずに検査
  naxus graph <main.nx>          # DI グラフと配置見積もり

DI オブジェクトの既定配置はヒープ・アリーナ。`naxus graph` でスタック候補を確認し、
候補のときだけ `compile --di-stack` を指定できます。

実行は LLVM ツール側（例: `mise run lli`）。"
    );
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();

    if args.len() <= 1 || args.iter().any(|a| a == "-h" || a == "--help") {
        print_usage();
        return ExitCode::SUCCESS;
    }

    let command = args[1].as_str();
    if command == "check" {
        return report(match &args[2..] {
            [input] => analyze(Path::new(input)).map(|_| ()),
            _ => Err("naxus check <main.nx>".into()),
        });
    }
    if command == "compile" {
        let input = match args.get(2) {
            Some(p) => PathBuf::from(p),
            None => {
                eprintln!("!> 入力 .nx を指定してください");
                return ExitCode::FAILURE;
            }
        };
        let di_stack = args.iter().any(|a| a == "--di-stack");
        let storage = if di_stack {
            DiStorage::Stack
        } else {
            DiStorage::Arena
        };
        let output = if let Some(pos) = args.iter().position(|a| a == "-o" || a == "--output") {
            args.get(pos + 1)
                .map(PathBuf::from)
                .unwrap_or_else(|| default_output_path(&input))
        } else {
            default_output_path(&input)
        };

        return report(compile_to_ll(&input, &output, storage));
    }

    if command == "graph" {
        let input = match args.get(2) {
            Some(p) => PathBuf::from(p),
            None => {
                eprintln!("!> main.nx を指定してください");
                return ExitCode::FAILURE;
            }
        };
        return match graph_main(&input) {
            Ok(()) => ExitCode::SUCCESS,
            Err(()) => ExitCode::FAILURE,
        };
    }

    if command.ends_with(".nx") || Path::new(command).extension().is_some_and(|e| e == "nx") {
        let input = PathBuf::from(command);
        let output = default_output_path(&input);
        return report(compile_to_ll(&input, &output, DiStorage::Arena));
    }

    if command == "repl" {
        repl();
        return ExitCode::SUCCESS;
    }

    eprintln!("!> 未知のコマンドです。`naxus --help`");
    ExitCode::FAILURE
}
