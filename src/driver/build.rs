use super::{CompileOptions, InputMode, Timings, artifact::Stage, compile_to_ll, incremental};
use crate::{native, project};
use naxus_syntax::manifest::Project;
use sha2::{Digest, Sha256};
use std::{
    fs,
    path::{Path, PathBuf},
};

pub(crate) fn clean(project: &Project) -> Result<(), String> {
    // Validate both profiles before removing the first file.
    let checked =
        |release| project::Output::checked(&project::profile(project, release), &project.name);
    for output in [checked(false)?, checked(true)?] {
        for file in [output.bin, output.stamp] {
            if file.exists() {
                fs::remove_file(&file).map_err(|e| format!("{}: {e}", file.display()))?;
            }
        }
    }
    incremental::Cache::clean_entry(&project.entry).map_err(|e| e.to_string())
}

pub(crate) fn build(
    project: &Project,
    release: bool,
    extra: &[PathBuf],
    timing: &mut Timings,
) -> Result<PathBuf, String> {
    let profile = project::profile(project, release);
    let output = project::Output::checked(&profile, &project.name)?;
    let dir = &profile.dir;
    fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    let stage = Stage::begin(dir, &format!(".{}.naxus-build", project.name))?;
    let ir = stage.path.join("main.ll");
    let exe = stage.path.join(&project.name);
    compile_to_ll(
        &project.entry,
        &ir,
        CompileOptions {
            input: InputMode::Incremental,
            ..Default::default()
        },
        timing,
    )?;
    native::link(&ir, &exe, profile.release, profile.level, extra)?;
    let bytes = fs::read(&exe).map_err(|e| e.to_string())?;
    fs::write(
        stage.path.join(&output.stamp_name),
        format!("{:x}", Sha256::digest(bytes)),
    )
    .map_err(|e| e.to_string())?;
    // Check ownership again after the potentially long compile and link.
    output.verify()?;
    let new = [project.name.clone(), output.stamp_name];
    let old = [&output.bin, &output.stamp]
        .iter()
        .zip(&new)
        .filter(|(path, _)| path.exists())
        .map(|(_, name)| name.clone())
        .collect::<Vec<_>>();
    stage.publish(&old, &new)?;
    Ok(output.bin)
}

/// A test suite is ephemeral. It never publishes over the application output.
pub(crate) fn build_test(
    program: naxus_syntax::Program,
    project: &Project,
    release: bool,
    dir: &Path,
    warn: impl FnMut(&naxus_syntax::Diagnostic),
) -> Result<PathBuf, String> {
    let profile = project::profile(project, release);
    let ir = dir.join("main.ll");
    let exe = dir.join("test");
    let module = super::emit_program(program, warn)?;
    fs::write(&ir, module).map_err(|e| e.to_string())?;
    let rt = naxus_syntax::load::sdk_root()
        .ok_or("SDK が見つかりません")?
        .join("runtime/naxus_test.c");
    native::link(&ir, &exe, profile.release, profile.level, &[rt])?;
    Ok(exe)
}
