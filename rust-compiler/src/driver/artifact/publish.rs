//! Stage on the destination filesystem. A writer owns the staging directory
//! exclusively. On failure, leave recoverable backups if restoration fails.
use std::{
    fs, io,
    path::{Path, PathBuf},
};

pub(in crate::driver) struct Stage {
    dir: PathBuf,
    pub(in crate::driver) path: PathBuf,
    preserve: bool,
}

impl Stage {
    pub(in crate::driver) fn begin(dir: &Path, lock: &str) -> Result<Self, String> {
        let path = dir.join(lock);
        fs::create_dir(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        Ok(Self {
            dir: dir.into(),
            path,
            preserve: false,
        })
    }

    /// All names are constructed by the driver. Publish the inventory last.
    pub(in crate::driver) fn publish(
        mut self,
        old: &[String],
        new: &[String],
    ) -> Result<(), String> {
        let backup = self.path.join(".backup");
        fs::create_dir(&backup).map_err(|e| e.to_string())?;
        let mut saved = 0;
        let mut installed = 0;
        let result = (|| -> io::Result<()> {
            for name in old {
                fs::rename(self.dir.join(name), backup.join(name))?;
                saved += 1;
            }
            for name in new {
                // Fail instead of replacing an unexpected destination.
                fs::hard_link(self.path.join(name), self.dir.join(name))?;
                installed += 1;
            }
            Ok(())
        })();
        if let Err(error) = result {
            for name in new[..installed].iter().rev() {
                if fs::remove_file(self.dir.join(name)).is_err() {
                    self.preserve = true;
                }
            }
            for name in &old[..saved] {
                let dest = self.dir.join(name);
                if !matches!(fs::symlink_metadata(&dest),Err(e) if e.kind()==io::ErrorKind::NotFound)
                    || fs::rename(backup.join(name), dest).is_err()
                {
                    self.preserve = true;
                }
            }
            if self.preserve {
                return Err(format!(
                    "復元に失敗しました。退避先 {}: {error}",
                    backup.display()
                ));
            }
            return Err(format!("{}: {error}", self.dir.display()));
        }
        Ok(())
    }
}

impl Drop for Stage {
    fn drop(&mut self) {
        if !self.preserve {
            let _ = fs::remove_dir_all(&self.path);
        }
    }
}

#[cfg(test)]
#[path = "publish.test.rs"]
mod tests;
