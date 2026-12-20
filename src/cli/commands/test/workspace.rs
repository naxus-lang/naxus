use super::{Result, err};
use std::{env, fs, path::PathBuf};
pub(super) struct Temp(pub(super) PathBuf);
impl Drop for Temp {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

impl Temp {
    pub(super) fn create() -> Result<Self> {
        let tmp = env::temp_dir().join(format!(
            "naxus-test-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos()
        ));
        fs::create_dir(&tmp).map_err(err)?;
        Ok(Self(tmp))
    }
}
