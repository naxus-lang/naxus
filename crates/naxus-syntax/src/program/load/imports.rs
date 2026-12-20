use super::*;

pub(super) fn is_ffi_file(path: &Path) -> bool {
    path.file_stem()
        .and_then(|s| s.to_str())
        .is_some_and(|stem| stem.ends_with("-ffi"))
}

fn directory_files(dir: &Path) -> Result<Vec<PathBuf>, String> {
    let error = |e: std::io::Error| format!("{}: ディレクトリ import: {e}", dir.display());
    let mut files = Vec::new();
    for entry in std::fs::read_dir(dir).map_err(error)? {
        let entry = entry.map_err(error)?;
        if entry.file_type().map_err(error)?.is_file()
            && entry.path().extension().is_some_and(|e| e == "nx")
        {
            if !crate::manifest::test_path(&entry.path()) {
                files.push(entry.path());
            }
        }
    }
    files.sort();
    Ok(files)
}

pub(super) fn validate_type_name_for_file(path: &Path, type_name: &str) -> Result<(), String> {
    let file_name = path
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or("不正なパスです")?;

    if file_name == ENTRY_FILE {
        if type_name != ENTRY_CLASS {
            return Err(format!(
                "{} のクラス名は {ENTRY_CLASS} にしてください（いま: {type_name}）",
                path.display()
            ));
        }
        return Ok(());
    }

    let stem = path
        .file_stem()
        .and_then(|s| s.to_str())
        .ok_or("不正なファイル名です")?;
    let expected = kebab_stem_to_class(stem);
    if type_name != expected {
        return Err(format!(
            "{}: 型名は {expected} にしてください（いま: {type_name}）",
            path.display()
        ));
    }
    Ok(())
}

pub(super) fn expected_type_from_path(path: &Path) -> Result<String, String> {
    let file_name = path
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or("import パスが不正です")?;
    if file_name == ENTRY_FILE {
        return Ok(ENTRY_CLASS.to_string());
    }
    let stem = path
        .file_stem()
        .and_then(|s| s.to_str())
        .ok_or("import パスが不正です")?;
    Ok(kebab_stem_to_class(stem))
}

/// The SDK is relocatable. Never infer a runtime location from the caller's cwd.
pub fn sdk_root() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let bin = exe.parent()?;
    let root = if bin.ends_with("bin") {
        bin.parent()?
    } else if bin.ends_with("target/debug") || bin.ends_with("target/release") {
        bin.parent()?.parent()?
    } else {
        return None;
    };
    root.join("runtime/naxus_rt.c")
        .is_file()
        .then(|| root.to_owned())
}

pub(crate) fn find_repo_subdir(start: &Path, name: &str) -> Option<PathBuf> {
    let mut dir = start.to_path_buf();
    loop {
        let sub = dir.join(name);
        if sub.is_dir() {
            return Some(sub);
        }
        if !dir.pop() {
            return sdk_root()
                .or_else(|| {
                    // The language server may run outside the SDK.
                    let path = std::env::var_os("PATH")?;
                    std::env::split_paths(&path)
                        .filter(|d| d.is_absolute())
                        .find_map(|d| {
                            let exe = d.join("naxus").canonicalize().ok()?;
                            let root = exe.parent()?.parent()?;
                            root.join("runtime/naxus_rt.c")
                                .is_file()
                                .then(|| root.to_owned())
                        })
                })
                .map(|root| root.join(name))
                .filter(|p| p.is_dir());
        }
    }
}

pub(crate) fn is_official_source(from: &Path, path: &Path) -> bool {
    from.parent()
        .and_then(|parent| find_repo_subdir(parent, "packages/@naxus"))
        .and_then(|root| root.canonicalize().ok())
        .is_some_and(|root| path.starts_with(root))
}

// Expand named package imports before parallel loading and cache tracking so
// only the selected declarations and their transitive imports are read.
pub(crate) fn expand_official(imports: Vec<crate::ast::ImportDecl>) -> Vec<crate::ast::ImportDecl> {
    use crate::ast::ImportDecl;
    let grouped = |i: &ImportDecl| {
        !i.names.is_empty()
            && i.path
                .strip_prefix("@naxus/")
                .is_some_and(|p| !p.contains('/'))
    };
    if !imports.iter().any(grouped) {
        return imports;
    }
    let mut expanded = Vec::with_capacity(imports.len());
    for i in imports {
        if grouped(&i) {
            for name in i.names {
                expanded.push(ImportDecl {
                    path: format!("{}/{}", i.path, class_to_kebab_stem(&name)),
                    names: vec![name],
                });
            }
        } else {
            expanded.push(i);
        }
    }
    expanded
}

pub(super) fn import_error(from: &Path, import: &str, error: String) -> String {
    use crate::lexer::{Lexer, Token};
    if let Ok(source)=std::fs::read_to_string(from)
        && let Ok(tokens)=Lexer::new(&source).tokenize()
        && let Some(pair)=tokens.windows(2).find(|pair|matches!((&pair[0].token,&pair[1].token),(Token::From,Token::StringLiteral(p)) if p==import || (p.starts_with("@naxus/") && import.starts_with(&format!("{p}/"))))){
        let pos=pair[1].span;
        let prefix=format!("{}: ",from.display());
        return format!("{}:{}:{}: {}",from.display(),pos.line,pos.col,error.strip_prefix(&prefix).unwrap_or(&error))
    }
    error
}

pub fn import_files(from: &Path, path: &str, directory: bool) -> Result<Vec<PathBuf>, String> {
    let resolved = resolve_import_path(from, path, directory)?;
    if crate::manifest::test_path(&resolved) {
        return Err(format!("テストファイルは import できません: {path}"));
    }
    if directory {
        directory_files(&resolved)
    } else {
        Ok(vec![resolved])
    }
}

pub(super) fn resolve_import_path(
    from_file: &Path,
    import_path: &str,
    directory: bool,
) -> Result<PathBuf, String> {
    let parent = from_file
        .parent()
        .ok_or_else(|| "import の基準ディレクトリがありません".to_string())?;

    if import_path == "@naxus/test" || import_path.starts_with("@naxus/test/") {
        return Err("@naxus/test はテスト専用です".into());
    }
    if !import_path.starts_with(['.', '/'])
        && !import_path.starts_with("@naxus/")
        && !import_path.starts_with("stdlib/")
        && !import_path.starts_with("packages/")
    {
        if let Some(p) = crate::manifest::Project::discover(parent)?
            && let Some(file) = p.resolve(from_file, import_path, directory)?
        {
            return Ok(file);
        }
        if import_path.starts_with('@') {
            return Err(format!("未定義の別名または依存: {import_path}"));
        }
    }
    let obsolete = import_path
        .strip_prefix("stdlib/")
        .or_else(|| import_path.strip_prefix("packages/naxus-"));
    if let Some(old) = obsolete {
        let new = old
            .strip_prefix("db-orm/")
            .map(|p| format!("orm/{p}"))
            .unwrap_or_else(|| old.to_owned());
        return Err(format!(
            "{}: import '{import_path}' は廃止されました。'@naxus/{new}' を使用してください",
            from_file.display()
        ));
    }
    if import_path.starts_with("packages/") {
        return Err(format!(
            "{}: import '{import_path}' は廃止されました。公式パッケージは '@naxus/…' を使用してください",
            from_file.display()
        ));
    }
    let candidate = if let Some(rest) = import_path.strip_prefix("@naxus/") {
        if rest
            .split('/')
            .any(|part| matches!(part, "" | "." | "..") || part.contains('\\'))
        {
            return Err(format!(
                "{}: 不正な公式 import '{import_path}'",
                from_file.display()
            ));
        }
        let root = find_repo_subdir(parent, "packages/@naxus").ok_or_else(|| {
            format!("{}: import '{import_path}' を解決できません（SDK の packages/@naxus が見つかりません）", from_file.display())
        })?;
        let mut path = root.join(rest);
        if !directory && path.extension().is_none() {
            path.set_extension("nx");
        }
        path
    } else {
        parent.join(import_path)
    };

    candidate.canonicalize().map_err(|_| {
        format!(
            "{}: import を解決できません: '{import_path}'（{} が見つかりません。`@naxus/…` / `./foo.nx` を確認してください）",
            from_file.display(),
            candidate.display()
        )
    })
}
