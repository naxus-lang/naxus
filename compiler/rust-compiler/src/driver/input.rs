use super::{Timings, incremental::Cache};
use naxus_syntax::{CheckedProgram, analysis, load};
use std::path::Path;

pub(crate) fn analyze(input: &Path, timing: &mut Timings) -> Result<CheckedProgram, String> {
    analysis::analyze_file(
        input,
        |warning| eprintln!("{warning}"),
        |name| timing.begin(name),
    )
    .map_err(|e| e.to_string())
}

pub(super) fn incremental(
    input: &Path,
    cache: &mut Cache,
    timing: &mut Timings,
) -> Result<CheckedProgram, String> {
    timing.begin("load");
    let program =
        load::load_with_detailed(input, cache).map_err(|err| err.diagnostic().to_string())?;
    if timing.enabled {
        cache.stats();
    }
    analysis::analyze_program(program, |w| cache.warn(w), |name| timing.begin(name))
        .map_err(|e| e.to_string())
}

pub(super) fn parallel(
    input: &Path,
    jobs: usize,
    timing: &mut Timings,
) -> Result<CheckedProgram, String> {
    timing.begin("load");
    let mut work = load::Work::default();
    let program = load::load_parallel_detailed(input, jobs, &mut work)
        .map_err(|e| e.diagnostic().to_string())?;
    if timing.enabled {
        for (name, duration) in [
            ("read", work.read),
            ("lex", work.lex),
            ("parse", work.parse),
        ] {
            eprintln!("timing work_{name} {} us", duration.as_micros());
        }
    }
    analysis::analyze_program(
        program,
        |warning| eprintln!("{warning}"),
        |name| timing.begin(name),
    )
    .map_err(|e| e.to_string())
}
