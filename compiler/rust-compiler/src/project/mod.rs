//! Discover the manifest and select an application profile. The CLI resolves
//! explicit --link paths before switching to the project working directory.
mod output;
use naxus_syntax::manifest::Project;
pub(crate) use output::Output;
use std::{env, path::PathBuf};

pub(crate) struct Profile {
    pub(crate) dir: PathBuf,
    pub(crate) release: bool,
    pub(crate) level: u8,
}

pub(crate) fn profile(project: &Project, release: bool) -> Profile {
    let (base, level) = project.profile(release);
    Profile {
        dir: base.join(if release { "release" } else { "debug" }),
        release,
        level,
    }
}

pub(crate) fn discover() -> Result<Project, String> {
    let cwd = env::current_dir().map_err(|e| e.to_string())?;
    let project = Project::discover(&cwd)?.ok_or(
        "naxus.toml が見つかりません。naxus new <name> または naxus check <main.nx> を使用してください",
    )?;
    env::set_current_dir(&project.root).map_err(|e| e.to_string())?;
    Ok(project)
}
