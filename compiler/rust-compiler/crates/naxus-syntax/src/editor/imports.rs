use super::*;
use crate::manifest::{Project, test_path};

pub(super) fn paths(file: &Path, prefix: &str) -> Vec<Symbol> {
    let Some(dir) = file.parent() else {
        return vec![];
    };
    let project = Project::discover(dir).ok().flatten();
    let official = load::find_repo_subdir(dir, "packages/@naxus");
    let (base, part) = prefix
        .rsplit_once('/')
        .map_or(("", prefix), |(base, part)| {
            (&prefix[..base.len() + 1], part)
        });
    let mut labels = BTreeSet::new();
    let official_root = base == "@naxus/";
    if base.is_empty() {
        labels.insert("@naxus/".to_string());
        if let Some(p) = &project {
            labels.extend(p.paths.keys().map(|name| format!("{name}/")));
        }
        labels.insert("./".to_owned());
        labels.insert("../".to_owned());
    }
    let resolved = if let Some(rest) = base.strip_prefix("@naxus/") {
        official
            .filter(|_| !rest.starts_with('/') && !rest.contains(".."))
            .map(|p| p.join(rest))
    } else if base.starts_with("./") || base.starts_with("../") {
        Some(dir.join(base))
    } else {
        project.and_then(|p| {
            p.resolve(file, base.trim_end_matches('/'), true)
                .ok()
                .flatten()
        })
    };
    if let Some(entries) = resolved.and_then(|dir| fs::read_dir(dir).ok()) {
        for entry in entries.flatten() {
            let path = entry.path();
            let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
                continue;
            };
            if name.starts_with('.')
                || test_path(&path)
                || path == file
                || (official_root && name == "test" && !test_path(file))
            {
                continue;
            }
            let Ok(kind) = entry.file_type() else {
                continue;
            };
            if kind.is_dir() {
                labels.insert(format!("{name}{}", if official_root { "" } else { "/" }));
            } else if kind.is_file() && name.ends_with(".nx") && base != "@naxus/test/" {
                labels.insert(if base.starts_with('@') {
                    name.trim_end_matches(".nx").into()
                } else {
                    name.into()
                });
            }
        }
    }
    labels
        .into_iter()
        .filter(|n| n.starts_with(part))
        .map(|n| Symbol::new(&n, Kind::Path, &format!("{base}{n}")))
        .collect()
}

pub(super) fn test_names(spec: bool) -> impl Iterator<Item = &'static str> {
    crate::testing::API_NAMES
        .iter()
        .copied()
        .filter(move |n| match *n {
            "Test" | "Mock" => !spec,
            "Spec" | "Server" | "TestApp" => spec,
            _ => true,
        })
}

pub(super) fn exports(file: &Path, path: &str) -> Vec<Symbol> {
    if path == "@naxus/test" && test_path(file) {
        return test_names(file.to_string_lossy().ends_with(".spec.nx"))
            .map(|name| Symbol::new(name, Kind::Type, name))
            .collect();
    }
    let mut names = BTreeSet::new();
    let dir = path.starts_with("@naxus/") && path.matches('/').count() == 1;
    for p in load::import_files(file, path, dir).unwrap_or_default() {
        let Some(stem) = p.file_stem().and_then(|s| s.to_str()) else {
            continue;
        };
        if !stem.ends_with("-ffi") {
            names.insert(crate::naming::kebab_stem_to_class(stem));
        }
    }
    names
        .into_iter()
        .map(|name| Symbol::new(&name, Kind::Type, &name))
        .collect()
}
