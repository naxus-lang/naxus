use super::{Result, err};
use naxus_syntax::manifest::test_path;
use std::{
    fs,
    path::{Path, PathBuf},
};

fn discover(dir: &Path, files: &mut Vec<PathBuf>) -> Result<()> {
    if dir.is_symlink() {
        return Err(format!("リンクされたテストディレクトリ: {}", dir.display()));
    }
    if !dir.exists() {
        return Ok(());
    }
    for item in fs::read_dir(dir).map_err(err)? {
        let item = item.map_err(err)?;
        let ty = item.file_type().map_err(err)?;
        let path = item.path();
        if ty.is_dir() && !path.join("naxus.toml").exists() {
            discover(&path, files)?
        }
        if ty.is_file() && test_path(&path) {
            files.push(path)
        }
    }
    Ok(())
}

pub(super) fn files() -> Result<Vec<PathBuf>> {
    let mut files = Vec::new();
    // Inspect the legacy directory for misplaced files as well.
    for dir in ["src", "spec", "tests"] {
        discover(Path::new(dir), &mut files)?;
    }
    files.sort_by(|a, b| (a.starts_with("spec"), a).cmp(&(b.starts_with("spec"), b)));
    Ok(files)
}

pub(super) fn is_spec(path: &Path) -> Result<bool> {
    let spec = path.to_string_lossy().ends_with(".spec.nx");
    if !path.starts_with(if spec { "spec" } else { "src" }) {
        return Err(format!(
            "{}: src/**/*.test.nx または spec/**/*.spec.nx に配置してください",
            path.display()
        ));
    }
    Ok(spec)
}
