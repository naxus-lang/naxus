//! Check ownership before building, before publishing and before cleaning.
use super::Profile;
use sha2::{Digest, Sha256};
use std::{
    fs,
    path::{Path, PathBuf},
};

pub(crate) struct Output {
    pub(crate) bin: PathBuf,
    pub(crate) stamp: PathBuf,
    pub(crate) stamp_name: String,
}

impl Output {
    pub(crate) fn checked(profile: &Profile, name: &str) -> Result<Self, String> {
        let stamp_name = format!(".{name}.naxus-sha256");
        let out = Self {
            bin: profile.dir.join(name),
            stamp: profile.dir.join(&stamp_name),
            stamp_name,
        };
        out.verify()?;
        Ok(out)
    }

    pub(crate) fn verify(&self) -> Result<(), String> {
        let dir = self.bin.parent().ok_or("出力ディレクトリがありません")?;
        for path in dir.ancestors().chain([
            Path::new(".naxus"),
            Path::new(".naxus/cache"),
            Path::new(".naxus/cache/v2"),
        ]) {
            if path.is_symlink() {
                return Err(format!("{} はシンボリックリンクです", path.display()));
            }
        }
        let bin = &self.bin;
        let stamp = &self.stamp;
        if bin.is_symlink() || stamp.is_symlink() {
            return Err("出力先がシンボリックリンクです".into());
        }
        if bin.try_exists().map_err(|e| e.to_string())? {
            let bytes = fs::read(bin).map_err(|e| e.to_string())?;
            if fs::read_to_string(stamp).ok() != Some(format!("{:x}", Sha256::digest(bytes))) {
                return Err(format!("{} は管理外または変更済みです", bin.display()));
            }
        } else if stamp.exists() {
            let contents = fs::read_to_string(stamp).map_err(|e| e.to_string())?;
            if contents.len() != 64 || !contents.bytes().all(|c| c.is_ascii_hexdigit()) {
                return Err(format!("{} は管理外です", stamp.display()));
            }
        }
        Ok(())
    }
}
