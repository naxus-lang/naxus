mod manifest;
mod publish;
use super::Timings;
pub(super) use manifest::write_units;
pub(super) use publish::Stage;
use std::{
    fs,
    io::{self, Read},
    path::Path,
};

/// Compare in bounded chunks, including on cache hits where the destination
/// may have been removed or edited independently of the compiler cache.
fn matches_ir(path: &Path, bytes: &[u8]) -> bool {
    let Ok(mut current) = fs::File::open(path) else {
        return false;
    };
    let mut buffer = [0u8; 16384];
    bytes.chunks(buffer.len()).all(|chunk| {
        let buf = &mut buffer[..chunk.len()];
        current.read_exact(buf).is_ok() && buf == chunk
    })
}

pub(super) fn write_ir(output: &Path, ir: &str, timing: &mut Timings) -> Result<(), String> {
    timing.begin("write");
    match fs::symlink_metadata(output) {
        Ok(meta) => {
            if !meta.is_file() {
                return Err(format!("{} は通常ファイルではありません", output.display()));
            }
            if meta.len() == ir.len() as u64 && matches_ir(output, ir.as_bytes()) {
                return Ok(());
            }
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            if let Some(parent) = output.parent() {
                fs::create_dir_all(parent)
                    .map_err(|_| "出力ディレクトリを作れません".to_string())?;
            }
        }
        Err(e) => return Err(format!("{}: {e}", output.display())),
    }
    super::replace::replace(output, &[ir.as_bytes()])
        .map_err(|_| "出力ファイルを書けません".to_string())
}
