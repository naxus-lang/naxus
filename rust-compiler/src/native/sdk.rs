//! Locate the SDK and native toolchain. No runtime selection here.
use std::{env, path::PathBuf, process::Command};

pub(super) fn compiler() -> Command {
    if let Some(cc) = env::var_os("CC").filter(|s| !s.is_empty()) {
        return Command::new(cc);
    }
    if cfg!(target_os = "macos") {
        let mut cmd = Command::new("xcrun");
        cmd.args(["--sdk", "macosx", "clang"]);
        cmd
    } else {
        Command::new("clang")
    }
}

pub(super) fn root() -> Result<PathBuf, String> {
    naxus_syntax::load::sdk_root().ok_or_else(|| {
        "runtime/naxus_rt.c がありません。mise のインストールを確認してください".into()
    })
}

pub(crate) fn doctor() -> Result<(), String> {
    let root = root()?;
    for file in [
        "packages/@naxus/http/http-router.nx",
        "packages/@naxus/app/module.nx",
        "runtime/naxus_core.c",
    ] {
        if !root.join(file).is_file() {
            return Err(format!("SDK に {file} がありません"));
        }
    }
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    super::llvm::doctor(&root)?;
    let output = compiler()
        .arg("--version")
        .output()
        .map_err(|e| format!("clang: {e}"))?;
    if !output.status.success() {
        return Err(String::from_utf8_lossy(&output.stderr).into_owned());
    }
    println!(
        "naxus {}\nSDK {}\n{}\ndoctor: OK",
        env!("CARGO_PKG_VERSION"),
        root.display(),
        String::from_utf8_lossy(&output.stdout)
            .lines()
            .next()
            .unwrap_or("clang")
    );
    Ok(())
}
