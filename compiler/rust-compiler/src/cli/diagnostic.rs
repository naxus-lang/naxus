use std::process::ExitCode;

pub(super) fn report(error: String) -> ExitCode {
    if error.contains("!>") {
        eprintln!("{error}");
    } else {
        eprintln!("!> {error}");
    }
    ExitCode::FAILURE
}
