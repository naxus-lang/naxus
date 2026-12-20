use naxus_syntax::load::MAX_PARSE_JOBS;

pub(super) fn print_usage() {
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
  naxus compile <main.nx> --emit-units <2..64> [--partition hash|di|calls] [--parse-jobs 1..{MAX_PARSE_JOBS}] -o <directory> [--di-stack] [--timings]
  naxus layout <main.nx>         # 具体型のサイズ、境界、フィールド位置（バイト）
  naxus graph <main.nx>          # DI グラフと配置見積もり

DI オブジェクトの既定配置はヒープ・アリーナ。`naxus graph` でスタック候補を確認し、
候補のときだけ `compile --di-stack` を指定できます。

macOS arm64 の build / run は SDK の LLVM で機械語を生成し、clang でリンクします。"
    );
}

pub(super) fn take_timings(args: &mut Vec<String>) -> bool {
    if !matches!(args.first().map(String::as_str), Some("compile" | "check")) {
        return false;
    }
    let original = args.len();
    args.retain(|arg| arg != "--timings");
    args.len() != original
}
