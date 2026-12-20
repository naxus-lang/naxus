//! Shared, side-effect free CLI/LSP project discovery and import rules.
use serde::Deserialize;
use std::{
    collections::BTreeMap,
    fs, io,
    path::{Component, Path, PathBuf},
};

type Result<T> = std::result::Result<T, String>;

#[derive(Deserialize, Default)]
#[serde(deny_unknown_fields, default)]
pub struct Profile {
    output: Option<PathBuf>,
    optimization: Option<u8>,
}

#[derive(Deserialize, Default)]
#[serde(deny_unknown_fields, default)]
struct Build {
    output: Option<PathBuf>,
    optimization: Option<u8>,
    debug: Profile,
    release: Profile,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields, rename_all = "kebab-case")]
pub struct Project {
    pub name: String,
    version: String,
    #[serde(default, deserialize_with = "parse_entry")]
    pub entry: PathBuf,
    #[serde(default)]
    pub(crate) paths: BTreeMap<String, PathBuf>,
    #[serde(default)]
    dependencies: BTreeMap<String, String>,
    #[serde(default)]
    dev_dependencies: BTreeMap<String, String>,
    #[serde(default)]
    build: Build,
    #[serde(skip)]
    pub root: PathBuf,
}

pub fn validate_name(name: &str) -> Result<()> {
    if !name.starts_with(|c: char| c.is_ascii_alphanumeric())
        || !name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    {
        return Err(
            "プロジェクト名は英数字で始め、英数字・ハイフン・下線を使用してください".into(),
        );
    }
    Ok(())
}

fn parse_entry<'de, D: serde::Deserializer<'de>>(d: D) -> std::result::Result<PathBuf, D::Error> {
    let entry = PathBuf::deserialize(d)?;
    if entry.as_os_str().is_empty() {
        return Err(serde::de::Error::custom("entry が空です"));
    }
    Ok(entry)
}
fn relative(p: &Path) -> bool {
    p.components().any(|c| matches!(c, Component::Normal(_)))
        && p.components()
            .all(|c| matches!(c, Component::Normal(_) | Component::CurDir))
}

pub fn test_path(p: &Path) -> bool {
    p.file_name()
        .and_then(|v| v.to_str())
        .is_some_and(|n| n.ends_with(".test.nx") || n.ends_with(".spec.nx"))
}

impl Project {
    pub fn discover(start: &Path) -> Result<Option<Self>> {
        for dir in start.ancestors() {
            let path = dir.join("naxus.toml");
            let source = match fs::read_to_string(&path) {
                Ok(s) => s,
                Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
                Err(e) => return Err(format!("{}: {e}", path.display())),
            };
            return Self::parse(dir, &source)
                .map(Some)
                .map_err(|e| format!("{}: {e}", path.display()));
        }
        Ok(None)
    }

    fn parse(dir: &Path, source: &str) -> Result<Self> {
        let mut p: Self = toml::from_str(source).map_err(|e| e.to_string())?;
        validate_name(&p.name)?;
        if p.version.trim().is_empty() {
            return Err("version が空です".into());
        }
        p.root = dir.to_owned();
        if p.entry.as_os_str().is_empty() {
            p.entry = match (
                dir.join("main.nx").is_file(),
                dir.join("src/main.nx").is_file(),
            ) {
                (true, true) => {
                    return Err(
                        "main.nx と src/main.nx が存在するため entry を指定してください".into(),
                    );
                }
                (_, true) => "src/main.nx".into(),
                _ => "main.nx".into(),
            };
        }
        if !relative(&p.entry) || !p.entry.ends_with("main.nx") {
            return Err("entry はプロジェクト内の main.nx を指定してください".into());
        }
        for (alias, path) in &p.paths {
            let key = alias.strip_prefix('@').unwrap_or(alias);
            if matches!(alias.as_str(), "@naxus" | "stdlib" | "packages")
                || validate_name(key).is_err()
                || path.as_os_str().is_empty()
                || path.is_absolute()
            {
                return Err(format!("paths: 不正または予約済みの別名・パス: {alias}"));
            }
        }
        for (name, version) in p.dependencies.iter().chain(&p.dev_dependencies) {
            let first = name.split('/').next().unwrap();
            let valid = match name.split_once('/') {
                Some((owner, package)) => {
                    owner
                        .strip_prefix('@')
                        .is_some_and(|s| validate_name(s).is_ok())
                        && validate_name(package).is_ok()
                }
                None => validate_name(name).is_ok(),
            };
            if first == "@naxus"
                || p.paths.contains_key(first)
                || !valid
                || version.trim().is_empty()
                || version.trim().starts_with('.')
                || version.contains(['/', '\\', ':'])
                || (p.dependencies.contains_key(name) && p.dev_dependencies.contains_key(name))
            {
                return Err(format!(
                    "依存名の衝突または不正な外部依存: {name}（内部パスは [paths]）"
                ));
            }
        }
        for (path, opt) in [
            (&p.build.output, p.build.optimization),
            (&p.build.debug.output, p.build.debug.optimization),
            (&p.build.release.output, p.build.release.optimization),
        ] {
            if path
                .as_ref()
                .is_some_and(|x| !relative(x) || x.starts_with(".naxus"))
            {
                return Err("build.output はプロジェクト内の相対パスを指定してください".into());
            }
            if opt.is_some_and(|x| x > 3) {
                return Err("optimization は 0〜3 です".into());
            }
        }
        Ok(p)
    }

    pub fn profile(&self, release: bool) -> (&Path, u8) {
        let profile = if release {
            &self.build.release
        } else {
            &self.build.debug
        };
        (
            profile
                .output
                .as_deref()
                .or(self.build.output.as_deref())
                .unwrap_or_else(|| Path::new("out")),
            profile
                .optimization
                .or(self.build.optimization)
                .unwrap_or(if release { 2 } else { 0 }),
        )
    }

    pub fn main(&self) -> Result<PathBuf> {
        let p = self.root.join(&self.entry);
        let real = p
            .canonicalize()
            .map_err(|e| format!("{}: {e}", p.display()))?;
        if !real.starts_with(&self.root) || !real.is_file() || !real.ends_with("main.nx") {
            return Err("entry がプロジェクト外または main.nx ではありません".into());
        }
        Ok(real)
    }

    pub fn resolve(&self, from: &Path, name: &str, directory: bool) -> Result<Option<PathBuf>> {
        let (base, tail) = name.split_once('/').unwrap_or((name, ""));
        if let Some(dir) = self.paths.get(base) {
            if tail
                .split('/')
                .any(|v| matches!(v, "." | "..") || v.contains('\\'))
                || tail.starts_with('/')
            {
                return Err(format!("不正なパス: {name}"));
            }
            let root = self
                .root
                .join(dir)
                .canonicalize()
                .map_err(|e| format!("{name}: {e}"))?;
            if !root.is_dir() {
                return Err(format!("別名の参照先がディレクトリではありません: {name}"));
            }
            let mut p = root.join(tail);
            if !directory && tail.is_empty() {
                return Err(format!("別名の後にファイル名が必要です: {name}"));
            }
            if !directory && p.extension().is_none() {
                p.set_extension("nx");
            }
            let real = p
                .canonicalize()
                .map_err(|e| format!("import を解決できません: '{name}' ({e})"))?;
            if !real.starts_with(root) {
                return Err(format!("別名の範囲外: {name}"));
            }
            return Ok(Some(real));
        }
        let matches = |n: &String| {
            name == n
                || name
                    .strip_prefix(n)
                    .is_some_and(|rest| rest.starts_with('/'))
        };
        if self.dev_dependencies.keys().any(matches) && !test_path(from) {
            return Err(format!("dev-dependencies の '{name}' はテスト専用です"));
        }
        if self
            .dependencies
            .keys()
            .chain(self.dev_dependencies.keys())
            .any(matches)
        {
            return Err(format!("外部パッケージ '{name}' の取得は未対応です"));
        }
        Ok(None)
    }
}
