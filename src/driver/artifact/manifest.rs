//! Split IR inventory. Filenames are implicit indices, never paths read from disk.
use super::publish::Stage;
use sha2::{Digest, Sha256};
use std::{fmt::Write, fs, io, path::Path};

const INVENTORY: &str = ".naxus-units";

fn hash(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn regular(path: &Path) -> Result<bool, String> {
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() => Ok(true),
        Ok(_) => Err(format!("{} は通常ファイルではありません", path.display())),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(format!("{}: {e}", path.display())),
    }
}

fn owned(dir: &Path, header: &str, count: usize) -> Result<Vec<String>, String> {
    let path = dir.join(INVENTORY);
    let inventory = if regular(&path)? {
        let text = fs::read_to_string(&path).map_err(|e| e.to_string())?;
        let mut lines = text.lines();
        if lines.next() != Some(header) {
            return Err(format!(
                "{} は別の入力または管理外の記録です",
                path.display()
            ));
        }
        let hashes: Vec<_> = lines.map(str::to_owned).collect();
        if !(2..=64).contains(&hashes.len())
            || hashes
                .iter()
                .any(|h| h.len() != 64 || !h.bytes().all(|b| b.is_ascii_hexdigit()))
        {
            return Err(format!("{} が壊れています", path.display()));
        }
        hashes
    } else {
        vec![]
    };
    let mut old = vec![];
    for i in 0..count.max(inventory.len()) {
        let name = format!("unit{i}.ll");
        let file = dir.join(&name);
        if !regular(&file)? {
            continue;
        }
        let Some(expected) = inventory.get(i) else {
            return Err(format!("{} は管理外です", file.display()));
        };
        if hash(&fs::read(&file).map_err(|e| e.to_string())?) != *expected {
            return Err(format!("{} は変更済みです", file.display()));
        }
        old.push(name);
    }
    if !inventory.is_empty() {
        old.push(INVENTORY.into())
    }
    Ok(old)
}

pub(in crate::driver) fn write_units(
    input: &Path,
    dir: &Path,
    units: &[String],
) -> Result<(), String> {
    let source = input.canonicalize().map_err(|e| e.to_string())?;
    let header = format!(
        "naxus-units-v1 {}",
        hash(source.as_os_str().as_encoded_bytes())
    );
    if dir.is_symlink() {
        return Err(format!("{} はシンボリックリンクです", dir.display()));
    }
    fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    let stage = Stage::begin(dir, ".naxus-emit")?;
    let mut new = Vec::with_capacity(units.len() + 1);
    let mut text = format!("{header}\n");
    for (i, unit) in units.iter().enumerate() {
        let name = format!("unit{i}.ll");
        fs::write(stage.path.join(&name), unit).map_err(|e| format!("{name}: {e}"))?;
        writeln!(&mut text, "{}", hash(unit.as_bytes())).unwrap();
        new.push(name);
    }
    fs::write(stage.path.join(INVENTORY), text).map_err(|e| e.to_string())?;
    new.push(INVENTORY.into());
    let old = owned(dir, &header, units.len())?;
    stage.publish(&old, &new)
}
