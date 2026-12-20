use crate::{
    driver::{Timings, analyze},
    project,
};
use std::path::PathBuf;

pub(super) fn run(args: &[String], timing: &mut Timings) -> Result<(), String> {
    let path = match args {
        [] => {
            let p = project::discover()?;
            p.main()?;
            p.entry
        }
        [file] => PathBuf::from(file),
        _ => return Err("naxus check <main.nx>".into()),
    };
    analyze(&path, timing)?;
    timing.finish();
    Ok(())
}
