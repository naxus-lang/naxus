use crate::{
    driver::{self, Timings},
    project::discover,
};
use std::{path::Path, process::ExitCode};

pub(super) fn prepare<'a>(
    args: &'a [String],
    timing: &mut Timings,
) -> Result<(std::path::PathBuf, &'a [String]), String> {
    let run = args[0] == "run";
    let mut rest = &args[1..];
    let mut release = false;
    let mut extra = Vec::new();
    while let Some((arg, tail)) = rest.split_first() {
        rest = tail;
        match arg.as_str() {
            "--release" if !release => release = true,
            "--link" if !rest.is_empty() => {
                let path = Path::new(&rest[0]);
                if !path.is_file()
                    || !matches!(
                        path.extension().and_then(|s| s.to_str()),
                        Some("c" | "o" | "a")
                    )
                {
                    return Err(format!(
                        "--link には .c / .o / .a ファイルを指定してください: {}",
                        path.display()
                    ));
                }
                extra.push(path.canonicalize().map_err(|e| e.to_string())?);
                rest = &rest[1..];
            }
            "--" if run => break,
            _ => return Err(format!("{}: 不正な引数 {arg}。naxus --help", args[0])),
        }
    }
    let p = discover()?;
    p.main()?;
    let bin = driver::build(&p, release, &extra, timing)?;

    Ok((bin, rest))
}

pub(super) fn execute(args: &[String], timing: &mut Timings) -> Result<ExitCode, String> {
    let (bin, _) = prepare(args, timing)?;
    println!("{}", bin.display());
    Ok(ExitCode::SUCCESS)
}
