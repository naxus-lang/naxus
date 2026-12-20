use std::{
    path::PathBuf,
    process::{Command, ExitCode},
};

pub(super) fn execute(bin: PathBuf, rest: &[String]) -> Result<ExitCode, String> {
    let mut cmd = Command::new(bin);
    cmd.args(rest);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        return Err(cmd.exec().to_string());
    }
    #[cfg(not(unix))]
    return Ok(ExitCode::from(
        cmd.status().map_err(|e| e.to_string())?.code().unwrap_or(1) as u8,
    ));
}
