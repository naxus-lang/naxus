//! A failed write must leave the previous IR or cache record intact.
use std::{
    fs,
    io::{self, Write},
    path::Path,
};

pub(super) fn replace(path: &Path, parts: &[&[u8]]) -> io::Result<()> {
    let temp = path.with_file_name(format!(".naxus-{}.tmp", std::process::id()));
    let mut file = fs::File::create_new(&temp)?;
    let result = (|| {
        for bytes in parts {
            file.write_all(bytes)?;
        }
        drop(file);
        fs::rename(&temp, path)
    })();
    if result.is_err() {
        let _ = fs::remove_file(temp);
    }
    result
}
