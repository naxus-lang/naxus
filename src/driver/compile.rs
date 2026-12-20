use super::{
    CompileOptions, InputMode, Timings,
    artifact::{write_ir, write_units},
    incremental::Cache,
    input,
};
use crate::codegen::{self, DiStorage};
use naxus_syntax::{Diagnostic, Program};
use std::path::Path;

/// Both test suites and the REPL synthesize their input before type checking.
pub(crate) fn emit_program(
    program: Program,
    warn: impl FnMut(&Diagnostic),
) -> Result<String, String> {
    let checked = naxus_syntax::analysis::analyze_program(program, warn, |_| {})
        .map_err(|d| d.to_string())?;
    codegen::emit_checked(&checked, DiStorage::Arena)
}

pub(crate) fn compile_to_ll(
    input: &Path,
    output: &Path,
    options: CompileOptions,
    timing: &mut Timings,
) -> Result<(), String> {
    let CompileOptions {
        input: source,
        storage,
        units,
        partition,
        mode,
    } = options;
    let mut cache = None;
    let checked = match source {
        InputMode::Incremental => {
            let mut state = Cache::open(input, matches!(storage, DiStorage::Stack), mode.key());
            timing.begin("lookup");
            if let Some(ir) = state.lookup() {
                if timing.enabled {
                    eprintln!("cache hit");
                }
                write_ir(output, &ir, timing)?;
                timing.finish();
                return Ok(());
            }
            let checked = input::incremental(input, &mut state, timing)?;
            cache = Some(state);
            checked
        }
        InputMode::Parallel(jobs) => input::parallel(input, jobs, timing)?,
        InputMode::Serial => input::analyze(input, timing)?,
    };
    if matches!(storage, DiStorage::Stack) {
        let report = checked.storage_report()?;
        if !report.stack_candidate {
            return Err(format!("スタック配置できません: {}", report.stack_note));
        }
    }

    timing.begin("emit");
    let mut parts = codegen::emit_units(&checked, storage, units, partition, mode)?;
    if units > 1 {
        timing.begin("write");
        write_units(input, output, &parts)?;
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
