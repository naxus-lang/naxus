//! `main.nx` エントリから import をたどって `Program` を組み立てる。

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

use crate::ast::{ClassDecl, FileDecl, FunctionAst, ModuleExport, Program, StructDecl, TopLevel};
use crate::naming::{class_to_kebab_stem, kebab_stem_to_class};
use crate::parser::parse_source_file;
use crate::sem::builtin::{LIST_BUILTIN, MAP_BUILTIN};
use crate::sem::decorators::DecoratorArtifacts;
use crate::sem::di::ResolvedDi;
use crate::sem::types::{is_primitive_type, struct_field_decl_type};

const ENTRY_CLASS: &str = "App";
const ENTRY_FILE: &str = "main.nx";

pub fn load_program(entry: &Path) -> Result<Program, String> {
    let entry = entry
        .canonicalize()
        .map_err(|_| format!("入力を解決できません: {}", entry.display()))?;
    if entry.file_name().and_then(|s| s.to_str()) != Some(ENTRY_FILE) {
        return Err(format!(
            "エントリは {ENTRY_FILE} にしてください（指定: {}）",
            entry.display()
        ));
    }

    let mut classes: HashMap<String, ClassDecl> = HashMap::new();
    let mut structs: HashMap<String, StructDecl> = HashMap::new();
    let mut class_files: HashMap<String, PathBuf> = HashMap::new();
    let mut struct_files: HashMap<String, PathBuf> = HashMap::new();
    let mut extern_fns: HashMap<String, FunctionAst> = HashMap::new();
    let mut visiting: HashSet<PathBuf> = HashSet::new();
    let mut loaded_files: HashSet<PathBuf> = HashSet::new();
    let mut module_exports: Vec<ModuleExport> = Vec::new();
    let mut imported_module_bindings: HashSet<String> = HashSet::new();
    load_file(
        &entry,
        &mut classes,
        &mut structs,
        &mut extern_fns,
        &mut class_files,
        &mut struct_files,
        &mut module_exports,
        &mut imported_module_bindings,
        &mut visiting,
        &mut loaded_files,
    )?;
    if classes.contains_key(MAP_BUILTIN) {
        return Err(format!(
            "class {MAP_BUILTIN} は組み込みです（ユーザー定義の class {MAP_BUILTIN} は書けません）"
        ));
    }
    if classes.contains_key(LIST_BUILTIN) {
        return Err(format!(
            "class {LIST_BUILTIN} は組み込みです（ユーザー定義の class {LIST_BUILTIN} は書けません）"
        ));
    }

    validate_all_struct_fields(&structs, &struct_files)?;
    validate_ctor_dependencies(&classes, &class_files, &structs)?;

    let app = classes
        .get(ENTRY_CLASS)
        .ok_or_else(|| format!("{ENTRY_FILE} に class {ENTRY_CLASS} が必要です"))?;

    if !app.methods.iter().any(|m| m.name == "run") {
        return Err(format!("class {ENTRY_CLASS} に run() が必要です"));
    }

    let mut items: Vec<TopLevel> = classes
        .into_values()
        .map(TopLevel::Class)
        .chain(structs.into_values().map(TopLevel::Struct))
        .chain(extern_fns.values().cloned().map(TopLevel::Function))
        .collect();
    items.sort_by(|a, b| top_level_name(a).cmp(top_level_name(b)));

    Ok(Program {
        items,
        module_exports,
        imported_module_bindings,
    })
}

fn top_level_name(item: &TopLevel) -> &str {
    match item {
        TopLevel::Class(c) => &c.name,
        TopLevel::Struct(s) => &s.name,
        TopLevel::Function(f) => &f.name,
    }
}

fn is_ffi_file(path: &Path) -> bool {
    path.file_stem()
        .and_then(|s| s.to_str())
        .is_some_and(|stem| stem.ends_with("-ffi"))
}

fn load_file(
    path: &Path,
    classes: &mut HashMap<String, ClassDecl>,
    structs: &mut HashMap<String, StructDecl>,
    extern_fns: &mut HashMap<String, FunctionAst>,
    class_files: &mut HashMap<String, PathBuf>,
    struct_files: &mut HashMap<String, PathBuf>,
    module_exports: &mut Vec<ModuleExport>,
    imported_module_bindings: &mut HashSet<String>,
    visiting: &mut HashSet<PathBuf>,
    loaded_files: &mut HashSet<PathBuf>,
) -> Result<(), String> {
    let canonical = path
        .canonicalize()
        .map_err(|_| format!("ファイルを解決できません: {}", path.display()))?;

    if loaded_files.contains(&canonical) {
        return Ok(());
    }

    if !visiting.insert(canonical.clone()) {
        return Err(format!(
            "{}: import に循環があります（同じ .nx を import 経路で二度たどっています）",
            path.display()
        ));
    }

    let source = std::fs::read_to_string(&canonical)
        .map_err(|_| format!("ファイルを読めません: {}", path.display()))?;
    let unit = parse_source_file(&source).map_err(|(line, msg)| {
        if line == 0 {
            format!("{}: {msg}", path.display())
        } else {
            format!("{}:{line}: {msg}", path.display())
        }
    })?;

    match &unit.decl {
        FileDecl::Class(class) => {
            validate_type_name_for_file(&canonical, &class.name)?;
            if classes.contains_key(&class.name) {
                return Err(format!("クラス名が重複しています: {}", class.name));
            }
            if structs.contains_key(&class.name) {
                return Err(format!("型名が class と struct で重複しています: {}", class.name));
            }
            let class_name = class.name.clone();
            classes.insert(class_name.clone(), class.clone());
            class_files.insert(class_name, canonical.clone());
        }
        FileDecl::Struct(st) => {
            validate_type_name_for_file(&canonical, &st.name)?;
            if structs.contains_key(&st.name) {
                return Err(format!("struct 名が重複しています: {}", st.name));
            }
            if classes.contains_key(&st.name) {
                return Err(format!("型名が class と struct で重複しています: {}", st.name));
            }
            let struct_name = st.name.clone();
            structs.insert(struct_name.clone(), st.clone());
            struct_files.insert(struct_name, canonical.clone());
        }
        FileDecl::Extern(fns) => {
            if !is_ffi_file(&canonical) {
                return Err(format!(
                    "{}: extern 専用ファイル名は `*-ffi.nx` にしてください",
                    path.display()
                ));
            }
            for f in fns {
                if extern_fns.contains_key(&f.name) {
                    return Err(format!("extern 関数名が重複しています: {}", f.name));
                }
                extern_fns.insert(f.name.clone(), f.clone());
            }
        }
        FileDecl::ModuleLet { name, init } => {
            if module_exports.iter().any(|e| e.name == *name) {
                return Err(format!("モジュール export 名が重複しています: {name}"));
            }
            module_exports.push(ModuleExport {
                name: name.clone(),
                init: init.clone(),
                source: canonical.clone(),
            });
        }
    }

    for import in unit.imports {
        let resolved = resolve_import_path(&canonical, &import.path)?;
        load_file(
            &resolved,
            classes,
            structs,
            extern_fns,
            class_files,
            struct_files,
            module_exports,
            imported_module_bindings,
            visiting,
            loaded_files,
        )?;
        for name in &import.names {
            if is_ffi_file(&resolved) {
                if !extern_fns.contains_key(name) {
                    return Err(format!(
                        "{}: import {{ {name} }} は {} に extern 宣言がありません",
                        path.display(),
                        resolved.display()
                    ));
                }
            } else if module_exports
                .iter()
                .any(|e| e.source == resolved && e.name == *name)
            {
                imported_module_bindings.insert(name.clone());
                continue;
            } else {
                let expected = expected_type_from_path(&resolved)?;
                if name != &expected {
                    return Err(format!(
                        "{}: import {{ {name} }} は {expected} または pgTable の export 名にしてください",
                        path.display()
                    ));
                }
            }
        }
    }

    loaded_files.insert(canonical.clone());
    visiting.remove(&canonical);
    Ok(())
}

fn validate_struct_field_type(
    st: &crate::ast::StructDecl,
    field: &crate::ast::StructField,
    di: &ResolvedDi,
) -> Result<(), crate::diagnostic::Diagnostic> {
    use crate::sem::builtin::{LIST_BUILTIN, MAP_BUILTIN};
    if st.type_params.contains(&field.type_name) {
        return Ok(());
    }
    if field.type_name == LIST_BUILTIN
        && field.type_args.len() == 1
        && st.type_params.contains(&field.type_args[0])
    {
        return Ok(());
    }
    if field.type_name == MAP_BUILTIN && !st.type_params.is_empty() {
        return Err(crate::diagnostic::Diagnostic::new(
            "ジェネリック struct の Map フィールドは MVP 未対応です".to_string(),
        ));
    }
    struct_field_decl_type(field, di).map(|_| ())
}

fn validate_all_struct_fields(
    structs: &HashMap<String, StructDecl>,
    struct_files: &HashMap<String, PathBuf>,
) -> Result<(), String> {
    let di = ResolvedDi {
        classes: HashMap::new(),
        structs: structs.clone(),
        extern_fns: HashMap::new(),
        query_templates: Vec::new(),
        providers: vec![],
        scope_providers: Default::default(),
        entry_class: ENTRY_CLASS.to_string(),
        entry_method: "run".to_string(),
        decorator_artifacts: DecoratorArtifacts::default(),
        module_globals: HashMap::new(),
        imported_globals: HashMap::new(),
        warnings: vec![],
    };
    for (name, st) in structs {
        let path = struct_files
            .get(name)
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| name.clone());
        for field in &st.fields {
            validate_struct_field_type(st, field, &di).map_err(|d| {
                format!(
                    "{path}: struct {name} のフィールド `{}`: {}",
                    field.name, d.message
                )
            })?;
        }
    }
    Ok(())
}

fn validate_type_name_for_file(path: &Path, type_name: &str) -> Result<(), String> {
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

fn expected_type_from_path(path: &Path) -> Result<String, String> {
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

fn find_repo_subdir(start: &Path, name: &str) -> Option<PathBuf> {
    let mut dir = start.to_path_buf();
    loop {
        let sub = dir.join(name);
        if sub.is_dir() {
            return Some(sub);
        }
        if !dir.pop() {
            return None;
        }
    }
}

fn find_stdlib_root(start: &Path) -> Option<PathBuf> {
    find_repo_subdir(start, "stdlib")
}

fn find_packages_root(start: &Path) -> Option<PathBuf> {
    find_repo_subdir(start, "packages")
}

fn resolve_import_path(from_file: &Path, import_path: &str) -> Result<PathBuf, String> {
    let canonical_from = from_file
        .canonicalize()
        .map_err(|_| format!("import の基準ファイルを解決できません: {}", from_file.display()))?;
    let parent = canonical_from
        .parent()
        .ok_or_else(|| "import の基準ディレクトリがありません".to_string())?;

    let candidate = if let Some(rest) = import_path.strip_prefix("stdlib/") {
        let stdlib = find_stdlib_root(parent).ok_or_else(|| {
            format!(
                "{}: import 'stdlib/…' を解決できません（リポジトリ直下の stdlib/ が見つかりません）",
                from_file.display()
            )
        })?;
        let mut path = stdlib.join(rest);
        if path.extension().is_none() {
            path.set_extension("nx");
        }
        path
    } else if let Some(rest) = import_path.strip_prefix("packages/") {
        let packages = find_packages_root(parent).ok_or_else(|| {
            format!(
                "{}: import 'packages/…' を解決できません（リポジトリ直下の packages/ が見つかりません）",
                from_file.display()
            )
        })?;
        let mut path = packages.join(rest);
        if path.extension().is_none() {
            path.set_extension("nx");
        }
        path
    } else {
        parent.join(import_path)
    };

    candidate.canonicalize().map_err(|_| {
        format!(
            "{}: import を解決できません: '{import_path}'（{} が見つかりません。`stdlib/…` / `packages/…` / `./foo.nx` を確認してください）",
            from_file.display(),
            candidate.display()
        )
    })
}

fn validate_ctor_dependencies(
    classes: &HashMap<String, ClassDecl>,
    class_files: &HashMap<String, PathBuf>,
    structs: &HashMap<String, StructDecl>,
) -> Result<(), String> {
    for (owner, class) in classes {
        let from = class_files
            .get(owner)
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| owner.clone());
        for param in &class.ctor_params {
            if crate::sem::decorators::is_decorator_definition_class(class) {
                if !matches!(
                    param.type_name.as_str(),
                    "string" | "double" | "int" | "boolean" | "ClassRef"
                ) {
                    return Err(format!(
                        "{from}: デコレータ定義 class の ctor は string / double / int / boolean / ClassRef のみです（いま: `{}`）",
                        param.type_name
                    ));
                }
                continue;
            }
            if param.type_name == crate::sem::types::PRIMITIVE_NATIVE {
                continue;
            }
            if is_primitive_type(&param.type_name) {
                return Err(format!(
                    "{from}: ctor の型 `{ty}` は MVP では未対応です（依存注入はクラス型のみ）",
                    ty = param.type_name
                ));
            }
            if structs.contains_key(&param.type_name) {
                return Err(format!(
                    "{from}: ctor の型 `{ty}` に struct は使えません（依存注入は class のみ）",
                    ty = param.type_name
                ));
            }
            if param.type_name == MAP_BUILTIN {
                continue;
            }
            if classes.contains_key(&param.type_name) {
                continue;
            }
            let stem = class_to_kebab_stem(&param.type_name);
            return Err(format!(
                "{from}: コンストラクタの型 {ty} がプログラムにありません。`import {{ {ty} }} from './{stem}.nx';` を追加するか、import パスを確認してください",
                ty = param.type_name
            ));
        }
    }
    Ok(())
}