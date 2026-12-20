use naxus_syntax::{format_di_graph, load_program, resolve, storage_report};
use std::path::Path;

/// Graph inspection intentionally stops before semantic checking.
pub(super) fn run(args: &[String]) -> Result<(), String> {
    let path = args.first().ok_or("main.nx を指定してください")?;
    let program = load_program(Path::new(path))?;
    let di = resolve(&program)?;
    let report = storage_report(&di)?;
    print!("{}", format_di_graph(&di, &report));
    Ok(())
}
