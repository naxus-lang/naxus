//! Link an LLVM module and its selected runtime into a native executable.
#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
mod llvm;
mod runtime;
mod sdk;

pub(crate) use sdk::doctor;
use std::{
    fs,
    path::{Path, PathBuf},
};

pub(crate) fn link(
    ir: &Path,
    bin: &Path,
    release: bool,
    level: u8,
    extra: &[PathBuf],
) -> Result<(), String> {
    let mut cmd = sdk::compiler();
    cmd.arg(format!("-O{level}"));
    if !release {
        cmd.arg("-g");
    }
    let root = sdk::root()?;
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    {
        let object = ir.with_extension("o");
        llvm::emit(&root, ir, &object, level)?;
        cmd.arg(object);
    }
    #[cfg(not(all(target_os = "macos", target_arch = "aarch64")))]
    cmd.arg("-Wno-override-module").arg(ir);
    cmd.args(extra);
    let source = fs::read_to_string(ir).map_err(|e| e.to_string())?;
    let test = extra
        .iter()
        .any(|file| file == &root.join("runtime/naxus_test.c"));
    runtime::apply(&mut cmd, &root, &source, test)?;
    let status = cmd
        .arg("-o")
        .arg(bin)
        .status()
        .map_err(|e| format!("clang: {e}"))?;
    if !status.success() {
        return Err(format!("ネイティブビルド失敗 ({status})"));
    }
    Ok(())
}
