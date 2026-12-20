//! Project commands. Legacy file commands deliberately bypass manifest discovery.
use super::{DiStorage, Timings, analyze, codegen, compile_to_ll, native};
use naxus_syntax::manifest::{Project, validate_name};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::{Command, ExitCode},
};

type Result<T> = std::result::Result<T, String>;
const VERSION: &str = env!("CARGO_PKG_VERSION");

pub(super) fn discover() -> Result<Project> {
    let cwd = env::current_dir().map_err(|e| e.to_string())?;
    let project=Project::discover(&cwd)?.ok_or("naxus.toml が見つかりません。naxus new <name> または naxus check <main.nx> を使用してください")?;
    env::set_current_dir(&project.root).map_err(|e| e.to_string())?;
    Ok(project)
}

const HELLO: &[(&str, &str)] = &[
    ("src/main.nx", include_str!("../examples/main.nx")),
    (
        "src/greeting-service.nx",
        "class GreetingService {\n  text() {\n    return \"Hello, Naxus!\";\n  }\n}\n",
    ),
    (
        "src/greeting-service.test.nx",
        include_str!("templates/greeting-service.test.nx"),
    ),
    (
        "spec/greeting.spec.nx",
        include_str!("templates/greeting.spec.nx"),
    ),
];

const HTTP: &[(&str, &str)] = &[
    ("src/main.nx", include_str!("templates/http/main.nx")),
    (
        "src/http-config.nx",
        include_str!("templates/http/http-config.nx"),
    ),
    (
        "src/health-controller.nx",
        include_str!("templates/http/health-controller.nx"),
    ),
    (
        "src/health-service.nx",
        include_str!("templates/http/health-service.nx"),
    ),
    (
        "src/health-service.test.nx",
        include_str!("templates/http/health-service.test.nx"),
    ),
    (
        "spec/health.spec.nx",
        include_str!("templates/http/health.spec.nx"),
    ),
];

fn new_project(args: &[String]) -> Result<()> {
    let (name, files) = match args {
        [name] => (name, HELLO),
        [name, flag, template] if flag == "--template" && template == "http" => (name, HTTP),
        _ => return Err("naxus new <name> [--template http]".into()),
    };
    validate_name(name)?;
    let root = Path::new(name);
    fs::create_dir(root).map_err(|e| format!("{name}: {e}"))?;
    for dir in ["src", "spec"] {
        fs::create_dir(root.join(dir)).map_err(|e| e.to_string())?;
    }
    let manifest =
        format!("name = \"{name}\"\nversion = \"0.1.0\"\n\n[paths]\n\"@app\" = \"./src\"\n");
    let common = [
        ("naxus.toml", manifest.as_str()),
        (".gitignore", "/out/\n/.naxus/\n"),
    ];
    for &(file, text) in common.iter().chain(files) {
        fs::write(root.join(file), text).map_err(|e| format!("{name}/{file}: {e}"))?;
    }
    println!("cd {name}\nnaxus run");
    Ok(())
}

pub(super) trait Commands {
    fn output(&self, release: bool) -> Result<(PathBuf, PathBuf)>;
    fn clean(&self) -> Result<()>;
    fn build(&self, release: bool, extra: &[PathBuf], timing: &mut Timings) -> Result<PathBuf>;
}
impl Commands for Project {
    fn output(&self, release: bool) -> Result<(PathBuf, PathBuf)> {
        let dir = self
            .profile(release)
            .0
            .join(if release { "release" } else { "debug" });
        for path in dir.ancestors().chain([
            Path::new(".naxus"),
            Path::new(".naxus/cache"),
            Path::new(".naxus/cache/v2"),
        ]) {
            if path.is_symlink() {
                return Err(format!("{} はシンボリックリンクです", path.display()));
            }
        }
        let bin = dir.join(&self.name);
        let stamp = dir.join(format!(".{}.naxus-sha256", self.name));
        if bin.is_symlink() || stamp.is_symlink() {
            return Err("出力先がシンボリックリンクです".into());
        }
        if bin.try_exists().map_err(|e| e.to_string())? {
            let bytes = fs::read(&bin).map_err(|e| e.to_string())?;
            if fs::read_to_string(&stamp).ok() != Some(format!("{:x}", Sha256::digest(bytes))) {
                return Err(format!("{} は管理外または変更済みです", bin.display()));
            }
        } else if stamp.exists() {
            let contents = fs::read_to_string(&stamp).map_err(|e| e.to_string())?;
            if contents.len() != 64 || !contents.bytes().all(|c| c.is_ascii_hexdigit()) {
                return Err(format!("{} は管理外です", stamp.display()));
            }
        }
        Ok((bin, stamp))
    }

    fn clean(&self) -> Result<()> {
        for (bin, stamp) in [self.output(false)?, self.output(true)?] {
            for file in [bin, stamp] {
                if file.exists() {
                    fs::remove_file(&file).map_err(|e| format!("{}: {e}", file.display()))?;
                }
            }
        }
        crate::incremental::Cache::clean_entry(&self.entry).map_err(|e| e.to_string())
    }

    fn build(&self, release: bool, extra: &[PathBuf], timing: &mut Timings) -> Result<PathBuf> {
        let (bin, stamp) = self.output(release)?;
        let dir = bin.parent().unwrap();
        fs::create_dir_all(dir).map_err(|e| e.to_string())?;
        let tmp = dir.join(format!(".naxus-{}", std::process::id()));
        fs::create_dir(&tmp).map_err(|e| format!("{}: {e}", tmp.display()))?;
        let result = (|| {
            let ir = tmp.join("main.ll");
            let exe = tmp.join("app");
            compile_to_ll(
                &self.entry,
                &ir,
                DiStorage::Arena,
                timing,
                true,
                1,
                None,
                "hash",
                codegen::Output::default(),
            )?;
            native::link(&ir, &exe, release, self.profile(release).1, extra)?;
            let bytes = fs::read(&exe).map_err(|e| e.to_string())?;
            fs::write(tmp.join("stamp"), format!("{:x}", Sha256::digest(bytes)))
                .map_err(|e| e.to_string())?;
            fs::rename(exe, &bin)
                .and_then(|_| fs::rename(tmp.join("stamp"), stamp))
                .map_err(|e| e.to_string())?;
            Ok(bin)
        })();
        let _ = fs::remove_dir_all(tmp);
        result
    }
}

pub(super) fn execute(args: &[String], timing: &mut Timings) -> Result<ExitCode> {
    let ok = ExitCode::SUCCESS;
    match args[0].as_str() {
        "test" | "spec" => return crate::runner::run(&discover()?, args, timing),
        "--version" | "-V" if args.len() == 1 => println!("naxus {VERSION}"),
        "doctor" if args.len() == 1 => native::doctor()?,
        "new" => new_project(&args[1..])?,
        "clean" if args.len() == 1 => discover()?.clean()?,
        "check" => {
            let p = discover()?;
            p.main()?;
            analyze(&p.entry, timing)?;
        }
        "build" | "run" => {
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
            let bin = p.build(release, &extra, timing)?;
            if run {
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
            println!("{}", bin.display());
        }
        _ => return Err("引数が不正です。naxus --help".into()),
    }
    Ok(ok)
}
