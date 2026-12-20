//! naxus: `.nx` → LLVM IR（`.ll`）。JIT は使わない。

mod codegen;
mod incremental;
mod json_ir;
#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
mod llvm;
mod native;
mod project;
mod runner;
mod visit;

use std::env;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Instant;

use crate::codegen::{DiStorage, emit_module};
use naxus_syntax::{
    Program, format_di_graph, load_program, parse_source_file, resolve, storage_report,
};

/// 既定: 入力パスを `out/` 以下にミラーした `.ll`（リポジトリ直下に出力しない）
fn default_output_path(input: &Path) -> PathBuf {
    PathBuf::from("out").join(input.with_extension("ll"))
}

#[derive(Default)]
struct Timings {
    enabled: bool,
    starts: Vec<(&'static str, Instant)>,
}
impl Timings {
    fn begin(&mut self, name: &'static str) {
        if self.enabled {
            self.starts.push((name, Instant::now()));
        }
    }
    fn finish(&mut self) {
        let Some(&(_, start)) = self.starts.first() else {
            return;
        };
        let end = Instant::now();
        self.starts.push(("total", end));
        for step in self.starts.windows(2) {
            eprintln!(
                "timing {} {} us",
                step[0].0,
                step[1].1.duration_since(step[0].1).as_micros()
            );
        }
        eprintln!("timing total {} us", end.duration_since(start).as_micros());
        self.starts.clear();
    }
}
impl Drop for Timings {
    fn drop(&mut self) {
        self.finish();
    }
}
fn analyze(
    input: &Path,
    timing: &mut Timings,
) -> Result<(Program, naxus_syntax::di::ResolvedDi), String> {
    naxus_syntax::diagnostic::analyze_file_with_phases(
        input,
        |warning| eprintln!("{warning}"),
        |name| timing.begin(name),
    )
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

fn compile_to_ll(
    input: &Path,
    output: &Path,
    storage: DiStorage,
    timing: &mut Timings,
    incremental: bool,
    units: usize,
    parse_jobs: Option<usize>,
    partition: &str,
    mode: codegen::Output,
) -> Result<(), String> {
    let mut cache = incremental
        .then(|| incremental::Cache::open(input, matches!(storage, DiStorage::Stack), mode.key()));
    let (program, di) = if let Some(cache) = cache.as_mut() {
        timing.begin("lookup");
        if let Some(ir) = cache.lookup() {
            if timing.enabled {
                eprintln!("cache hit");
            }
            write_ir(output, &ir, timing)?;
            timing.finish();
            return Ok(());
        }
        timing.begin("load");
        let program = naxus_syntax::load::load_with(input, cache)
            .map_err(|err| naxus_syntax::Diagnostic::from_loader(err).to_string())?;
        if timing.enabled {
            cache.stats();
        }
        naxus_syntax::diagnostic::analyze_program(
            program,
            |w| cache.warn(w),
            |name| timing.begin(name),
        )
        .map_err(|e| e.to_string())?
    } else if let Some(jobs) = parse_jobs {
        timing.begin("load");
        let mut work = naxus_syntax::load::Work::default();
        let program = naxus_syntax::load::load_parallel(input, jobs, &mut work)
            .map_err(|e| naxus_syntax::Diagnostic::from_loader(e).to_string())?;
        if timing.enabled {
            for (name, duration) in [
                ("read", work.read),
                ("lex", work.lex),
                ("parse", work.parse),
            ] {
                eprintln!("timing work_{name} {} us", duration.as_micros());
            }
        }
        naxus_syntax::diagnostic::analyze_program(
            program,
            |warning| eprintln!("{warning}"),
            |name| timing.begin(name),
        )
        .map_err(|e| e.to_string())?
    } else {
        analyze(input, timing)?
    };
    if matches!(storage, DiStorage::Stack) {
        let report = storage_report(&di)?;
        if !report.stack_candidate {
            return Err(format!("スタック配置できません: {}", report.stack_note));
        }
    }

    timing.begin("emit");
    let mut parts = codegen::emit_units(&program, &di, storage, units, partition, mode)?;
    if units > 1 {
        timing.begin("write");
        fs::create_dir_all(output).map_err(|e| format!("{}: {e}", output.display()))?;
        for (index, part) in parts.iter().enumerate() {
            let path = output.join(format!("unit{index}.ll"));
            fs::write(&path, part).map_err(|e| format!("{}: {e}", path.display()))?;
        }
        timing.finish();
        return Ok(());
    }
    let ir = parts.pop().unwrap();
    write_ir(output, &ir, timing)?;
    if let Some(cache) = cache {
        timing.begin("cache_store");
        if !cache.save(ir) && timing.enabled {
            eprintln!("cache unavailable");
        }
    }
    timing.finish();
    Ok(())
}

fn write_ir(output: &Path, ir: &str, timing: &mut Timings) -> Result<(), String> {
    timing.begin("write");
    if let Some(parent) = output.parent() {
        fs::create_dir_all(parent).map_err(|_| "出力ディレクトリを作れません".to_string())?;
    }
    fs::write(output, ir).map_err(|_| "出力ファイルを書けません".to_string())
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
naxus — `.nx` から LLVM IR を出力

使い方:
  naxus --version | doctor
  naxus new <name> [--template http]
  naxus check [main.nx] [--timings]
  naxus build [--release] [--link <file>]
  naxus run [--release] [--link <file>] [-- <args>...]
  naxus test [--all] [--jobs N] [--coverage] [--release] [--list] [--json|--junit] [filter]
  naxus spec [--release] [--list] [--json|--junit] [filter]
  naxus clean
  naxus compile <main.nx> [-o <output.ll>] [--di-stack] [--timings] [--incremental]\n    [--entry main|host|baremetal] [--runtime auto|none] [--no-extern] [--async-driver clock]
  naxus compile <main.nx> --emit-units <2..64> [--partition hash|di|calls] [--parse-jobs 1..64] -o <directory> [--di-stack] [--timings]
  naxus layout <main.nx>         # 具体型のサイズ、境界、フィールド位置（バイト）
  naxus graph <main.nx>          # DI グラフと配置見積もり

DI オブジェクトの既定配置はヒープ・アリーナ。`naxus graph` でスタック候補を確認し、
候補のときだけ `compile --di-stack` を指定できます。

macOS arm64 の build / run は SDK の LLVM で機械語を生成し、clang でリンクします。"
    );
}

fn main() -> ExitCode {
    let mut args: Vec<String> = env::args().collect();
    let mut timing = Timings::default();
    if matches!(args.get(1).map(String::as_str), Some("compile" | "check")) {
        args.retain(|arg| {
            if arg == "--timings" {
                timing.enabled = true;
                false
            } else {
                true
            }
        });
    }

    if args.len() <= 1
        || args
            .iter()
            .take_while(|a| a.as_str() != "--")
            .any(|a| a == "-h" || a == "--help")
    {
        print_usage();
        return ExitCode::SUCCESS;
    }

    let command = args[1].as_str();
    if matches!(
        command,
        "test" | "spec" | "--version" | "-V" | "doctor" | "new" | "build" | "run" | "clean"
    ) || (command == "check" && args.len() == 2)
    {
        return project::execute(&args[1..], &mut timing).unwrap_or_else(|e| report(Err(e)));
    }
    if command == "layout" {
        let [input] = &args[2..] else {
            return report(Err("naxus layout <main.nx>".into()));
        };
        return report(analyze(Path::new(input), &mut timing).map(|(_, di)| {
            for (name, layout) in &di.layouts {
                println!(
                    "{name} size={} align={} stride={}",
                    layout.size,
                    layout.align,
                    layout.stride()
                );
                for (field, pos) in di.structs[name].fields.iter().zip(&layout.fields) {
                    println!("  {} @ {}", field.name, pos.offset);
                }
            }
        }));
    }
    if command == "check" {
        return report(match &args[2..] {
            [input] => analyze(Path::new(input), &mut timing).map(|_| timing.finish()),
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
        let mode = match codegen::Output::parse(&args[3..]) {
            Ok(v) => v,
            Err(e) => return report(Err(e)),
        };
        let di_stack = mode.stack() || args.iter().any(|a| a == "--di-stack");
        let storage = if di_stack {
            DiStorage::Stack
        } else {
            DiStorage::Arena
        };
        let incremental = args.iter().any(|a| a == "--incremental");
        let units = if let Some(pos) = args.iter().position(|a| a == "--emit-units") {
            let Some(n) = args
                .get(pos + 1)
                .and_then(|v| v.parse::<usize>().ok())
                .filter(|n| (2..=64).contains(n))
            else {
                return report(Err("--emit-units には 2〜64 を指定してください".into()));
            };
            if incremental {
                return report(Err("--emit-units と --incremental は併用できません".into()));
            }
            if !args
                .windows(2)
                .any(|a| matches!(a[0].as_str(), "-o" | "--output") && !a[1].starts_with('-'))
            {
                return report(Err(
                    "--emit-units には -o で出力ディレクトリを指定してください".into(),
                ));
            }
            n
        } else {
            1
        };
        let output = if let Some(pos) = args.iter().position(|a| a == "-o" || a == "--output") {
            args.get(pos + 1)
                .map(PathBuf::from)
                .unwrap_or_else(|| default_output_path(&input))
        } else {
            default_output_path(&input)
        };

        let parse_jobs = if let Some(i) = args.iter().position(|a| a == "--parse-jobs") {
            let Some(n) = args
                .get(i + 1)
                .and_then(|a| a.parse::<usize>().ok())
                .filter(|n| (1..=64).contains(n))
            else {
                return report(Err("--parse-jobs には 1〜64 を指定してください".into()));
            };
            if incremental {
                return report(Err("--incremental と --parse-jobs は併用できません".into()));
            }
            Some(n)
        } else {
            None
        };
        let partition = if let Some(i) = args.iter().position(|a| a == "--partition") {
            match args.get(i + 1).map(String::as_str) {
                Some(v @ ("hash" | "di" | "calls")) if units > 1 => v,
                _ => {
                    return report(Err(
                        "--partition hash|di|calls には --emit-units が必要です".into(),
                    ));
                }
            }
        } else {
            "hash"
        };
        return report(
            compile_to_ll(
                &input,
                &output,
                storage,
                &mut timing,
                incremental,
                units,
                parse_jobs,
                partition,
                mode,
            )
            .inspect(|_| eprintln!("wrote {}", output.display())),
        );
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
        return report(
            compile_to_ll(
                &input,
                &output,
                DiStorage::Arena,
                &mut timing,
                false,
                1,
                None,
                "hash",
                Default::default(),
            )
            .inspect(|_| eprintln!("wrote {}", output.display())),
        );
    }

    if command == "repl" {
        repl();
        return ExitCode::SUCCESS;
    }

    eprintln!("!> 未知のコマンドです。`naxus --help`");
    ExitCode::FAILURE
}
