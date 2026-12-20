//! Resolve SDK paths and external libraries only for the selected inputs.
mod plan;
use plan::Input;
use std::{
    env,
    path::{Path, PathBuf},
    process::Command,
};

fn pg_config(arg: &str) -> Result<String, String> {
    let output = Command::new("pg_config")
        .arg(arg)
        .output()
        .map_err(|e| format!("pg_config (libpq): {e}"))?;
    if !output.status.success() {
        return Err(format!("pg_config {arg} failed"));
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}

fn openssl(cmd: &mut Command) {
    let prefix = env::var_os("OPENSSL_DIR").map(PathBuf::from).or_else(|| {
        if !cfg!(target_os = "macos") {
            return None;
        }
        ["/opt/homebrew/opt/openssl@3", "/usr/local/opt/openssl@3"]
            .into_iter()
            .map(PathBuf::from)
            .find(|p| p.is_dir())
    });
    if let Some(dir) = prefix {
        cmd.arg("-I")
            .arg(dir.join("include"))
            .arg("-L")
            .arg(dir.join("lib"));
    }
}

pub(super) fn apply(cmd: &mut Command, root: &Path, ir: &str, test: bool) -> Result<(), String> {
    for input in plan::select(ir, test)? {
        match input {
            Input::Unit(name) => {
                cmd.arg(root.join(format!("runtime/naxus_{name}.c")));
            }
            Input::Source(path) => {
                cmd.arg(root.join(path));
            }
            Input::Flag(flag) => {
                cmd.arg(flag);
            }
            Input::OpenSsl => openssl(cmd),
            Input::Libpq => {
                cmd.arg("-I")
                    .arg(pg_config("--includedir")?)
                    .arg("-L")
                    .arg(pg_config("--libdir")?)
                    .arg("-lpq");
            }
        }
    }
    Ok(())
}
