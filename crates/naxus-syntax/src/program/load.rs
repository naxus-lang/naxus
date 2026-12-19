//! `main.nx` エントリから import をたどって `Program` を組み立てる。

mod parallel;
pub use parallel::{Work, load_parallel};
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

use crate::ast::{
    ClassDecl, DeclKind, FileDecl, FunctionAst, ModuleExport, Program, StructDecl, StructField,
    TopLevel,
};
use crate::diagnostic::Diagnostic;
use crate::naming::{class_to_kebab_stem, kebab_stem_to_class};
use crate::parser::parse_source_file;
use crate::sem::builtin::{LIST_BUILTIN, MAP_BUILTIN};
use crate::sem::decorators::DecoratorArtifacts;
use crate::sem::di::ResolvedDi;
use crate::sem::generics::{check_arity, ensure_monomorph_in_map, validate_spread};
use crate::sem::types::{is_primitive_type, split_angle_type, struct_field_decl_type};

pub use super::constants::bind_constants;

const ENTRY_CLASS: &str = "App";
const ENTRY_FILE: &str = "main.nx";

#[derive(Default)]
struct Externs {
    functions: HashMap<String, FunctionAst>,
    resources: std::collections::BTreeMap<String, crate::ast::Decorator>,
    // Import checks must resolve each symbol to its declaring module.
    files: HashMap<String, PathBuf>,
}

pub fn load_program(entry: &Path) -> Result<Program, String> {
    load_with(entry, &mut DefaultLoader)
}

/// Hooks see the raw, unbound AST and each import in declaration order.
pub trait SourceLoader {
    fn test_entry(&self) -> Option<&Path> {
        None
    }
    fn load_source(&mut self, path: &Path) -> Result<crate::ast::SourceFile, String> {
        let source = self
            .read(path)
            .map_err(|_| format!("ファイルを読めません: {}", path.display()))?;
        self.parse(path, &source).map_err(|(line, msg)| {
            if line == 0 {
                format!("{}: {msg}", path.display())
            } else {
                format!("{}:{line}: {msg}", path.display())
            }
        })
    }
    fn prepare_imports(
        &mut self,
        _from: &Path,
        _imports: &[crate::ast::ImportDecl],
    ) -> Vec<Result<Vec<PathBuf>, String>> {
        Vec::new()
    }
    fn read(&mut self, path: &Path) -> std::io::Result<String> {
        std::fs::read_to_string(path)
    }

    fn parse(
        &mut self,
        _path: &Path,
        source: &str,
    ) -> Result<crate::ast::SourceFile, (usize, &'static str)> {
        parse_source_file(source)
    }
    fn imported(&mut self, _from: &Path, _path: &str, _directory: bool, _files: &[PathBuf]) {}
}

struct DefaultLoader;
impl SourceLoader for DefaultLoader {}

pub fn load_with(entry: &Path, loader: &mut dyn SourceLoader) -> Result<Program, String> {
    let entry = entry
        .canonicalize()
        .map_err(|_| format!("入力を解決できません: {}", entry.display()))?;
    if entry.file_name().and_then(|s| s.to_str()) != Some(ENTRY_FILE)
        && loader.test_entry() != Some(entry.as_path())
    {
        return Err(format!(
            "エントリは {ENTRY_FILE} にしてください（指定: {}）",
            entry.display()
        ));
    }

    let mut classes: HashMap<String, ClassDecl> = HashMap::new();
    let mut structs: HashMap<String, StructDecl> = HashMap::new();
    let mut class_files: HashMap<String, PathBuf> = HashMap::new();
    let mut struct_files: HashMap<String, PathBuf> = HashMap::new();
    let mut ffi = Externs::default();
    let mut visiting: HashSet<PathBuf> = HashSet::new();
    let mut loaded_files: HashSet<PathBuf> = HashSet::new();
    let mut module_exports: Vec<ModuleExport> = Vec::new();
    let mut imported_module_bindings: HashSet<String> = HashSet::new();
    let mut direct_imports = HashMap::new();
    load_file(
        loader,
        &entry,
        &mut direct_imports,
        &mut classes,
        &mut structs,
        &mut ffi,
        &mut class_files,
        &mut struct_files,
        &mut module_exports,
        &mut imported_module_bindings,
        &mut visiting,
        &mut loaded_files,
    )?;
    if classes.values().any(crate::di::class_uses_pg) {
        let path = "@naxus/db/legacy-pg.nx";
        let file = resolve_import_path(&entry, path, false)?;
        loader.imported(&entry, path, false, std::slice::from_ref(&file));
        load_file(
            loader,
            &file,
            &mut direct_imports,
            &mut classes,
            &mut structs,
            &mut ffi,
            &mut class_files,
            &mut struct_files,
            &mut module_exports,
            &mut imported_module_bindings,
            &mut visiting,
            &mut loaded_files,
        )?;
    }
    for name in ffi.resources.keys() {
        if classes.contains_key(name)
            || structs.contains_key(name)
            || is_primitive_type(name)
            || matches!(
                name.as_str(),
                "native" | "void" | "Error" | "List" | "Map" | "Array" | "Slice" | "NativeHandle"
            )
        {
            return Err(format!("extern type {name} は既存の型と重複しています"));
        }
    }
    for name in [
        "Array",
        "Slice",
        "NativeHandle",
        "Ref",
        "MutRef",
        "Ptr",
        "CStr",
        "CBytes",
        "CStrArray",
        "CInt",
        "CUInt",
        "CSize",
    ] {
        if classes.contains_key(name) || structs.contains_key(name) {
            return Err(format!("{name} は組み込みの型名です"));
        }
    }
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

    validate_all_struct_fields(&mut structs, &struct_files)?;
    validate_ctor_dependencies(&classes, &class_files, &structs)?;

    let app = classes
        .get(ENTRY_CLASS)
        .filter(|app| app.kind == DeclKind::Class)
        .ok_or_else(|| format!("{ENTRY_FILE} に class {ENTRY_CLASS} が必要です"))?;

    if !app.methods.iter().any(|m| m.name == "run") {
        return Err(format!("class {ENTRY_CLASS} に run() が必要です"));
    }

    let mut items: Vec<TopLevel> = classes
        .into_values()
        .map(TopLevel::Class)
        .chain(structs.into_values().map(|s| {
            if s.is_enum() {
                TopLevel::Enum(s)
            } else {
                TopLevel::Struct(s)
            }
        }))
        .chain(ffi.functions.into_values().map(TopLevel::Function))
        .collect();
    items.sort_by(|a, b| top_level_name(a).cmp(top_level_name(b)));

    Ok(Program {
        resources: ffi.resources,
        direct_imports,
        items,
        module_exports,
        imported_module_bindings,
    })
}

fn top_level_name(item: &TopLevel) -> &str {
    match item {
        TopLevel::Class(c) => &c.name,
        TopLevel::Struct(s) | TopLevel::Enum(s) => &s.name,
        TopLevel::Function(f) => &f.name,
    }
}

fn is_ffi_file(path: &Path) -> bool {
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

fn load_file(
    loader: &mut dyn SourceLoader,
    path: &Path,
    direct_imports: &mut HashMap<String, Vec<String>>,
    classes: &mut HashMap<String, ClassDecl>,
    structs: &mut HashMap<String, StructDecl>,
    ffi: &mut Externs,
    class_files: &mut HashMap<String, PathBuf>,
    struct_files: &mut HashMap<String, PathBuf>,
    module_exports: &mut Vec<ModuleExport>,
    imported_module_bindings: &mut HashSet<String>,
    visiting: &mut HashSet<PathBuf>,
    loaded_files: &mut HashSet<PathBuf>,
) -> Result<(), String> {
    // The entry and explicit imports are canonical. Directory imports enumerate
    // regular files directly under a canonical directory (no symlinks).
    let canonical = path.to_owned();

    if loaded_files.contains(&canonical) {
        return Ok(());
    }

    if !visiting.insert(canonical.clone()) {
        return Err(format!(
            "{}: import に循環があります（同じ .nx を import 経路で二度たどっています）",
            path.display()
        ));
    }

    let unit = loader.load_source(&canonical)?;
    let mut imports = HashSet::new();
    match &unit.decl {
        FileDecl::Class(class) => {
            if class.decorators.iter().any(|d| d.name == "#Mock") {
                return Err(format!("{}: @Mock() はテスト専用です", path.display()));
            }
            if loader.test_entry() != Some(canonical.as_path()) {
                validate_type_name_for_file(&canonical, &class.name)?;
            }
            if classes.contains_key(&class.name) {
                return Err(format!("クラス名が重複しています: {}", class.name));
            }
            if structs.contains_key(&class.name) {
                return Err(format!(
                    "型名が class と struct で重複しています: {}",
                    class.name
                ));
            }
            for (member, init) in &unit.constants {
                if class.methods.iter().any(|m| m.name == *member) {
                    return Err(format!("{}.{member} が重複しています", class.name));
                }
                module_exports.push(ModuleExport {
                    name: format!("{}.{member}", class.name),
                    init: init.clone(),
                    source: canonical.clone(),
                });
            }
            let class_name = class.name.clone();
            let mut loaded = class.clone();
            loaded.source = Some(canonical.clone());
            classes.insert(class_name.clone(), loaded);
            class_files.insert(class_name, canonical.clone());
        }
        FileDecl::Struct(st) | FileDecl::Enum(st) => {
            validate_type_name_for_file(&canonical, &st.name)?;
            if structs.contains_key(&st.name) {
                return Err(format!("struct 名が重複しています: {}", st.name));
            }
            if classes.contains_key(&st.name) {
                return Err(format!(
                    "型名が class と struct で重複しています: {}",
                    st.name
                ));
            }
            let struct_name = st.name.clone();
            structs.insert(struct_name.clone(), st.clone());
            struct_files.insert(struct_name, canonical.clone());
        }
        FileDecl::Extern {
            resources: tags,
            functions: fns,
        } => {
            if !is_ffi_file(&canonical) {
                return Err(format!(
                    "{}: extern 専用ファイル名は `*-ffi.nx` にしてください",
                    path.display()
                ));
            }
            for (tag, dec) in tags {
                if ffi.files.insert(tag.clone(), canonical.clone()).is_some() {
                    return Err(format!("extern type が重複しています: {tag}"));
                }
                let [crate::ast::Expr::String(release)] = dec.args.as_slice() else {
                    return Err(format!(
                        "extern type {tag}: 解放関数名を文字列で指定してください"
                    ));
                };
                let handle = format!("NativeHandle<{tag}>");
                if !fns.iter().any(|f| {
                    f.name == *release && f.return_type_name == "void"
                        && matches!(f.params.as_slice(), [p] if !p.is_variadic && p.type_name == handle)
                }) {
                    return Err(format!("{}: 解放関数 {release}(handle: {handle}): void が必要です", path.display()));
                }
                ffi.resources.insert(tag.clone(), dec.clone());
            }
            for f in fns {
                if ffi
                    .files
                    .insert(f.name.clone(), canonical.clone())
                    .is_some()
                {
                    return Err(format!("extern 関数名が重複しています: {}", f.name));
                }
                ffi.functions.insert(f.name.clone(), f.clone());
            }
        }
    }

    let mut edges = Vec::new();
    let declarations = expand_official(unit.imports);
    let mut prepared = loader
        .prepare_imports(&canonical, &declarations)
        .into_iter();
    for import in declarations {
        let directory = import.names.is_empty();
        let files = prepared
            .next()
            .unwrap_or_else(|| import_files(&canonical, &import.path, directory))
            .map_err(|e| import_error(&canonical, &import.path, e))?;
        loader.imported(&canonical, &import.path, directory, &files);
        for resolved in files {
            let names = if !directory {
                import.names.clone()
            } else if is_ffi_file(&resolved) {
                vec![]
            } else {
                vec![expected_type_from_path(&resolved)?]
            };
            load_file(
                loader,
                &resolved,
                direct_imports,
                classes,
                structs,
                ffi,
                class_files,
                struct_files,
                module_exports,
                imported_module_bindings,
                visiting,
                loaded_files,
            )?;
            for name in &names {
                if imports.insert(name.clone()) {
                    edges.push(name.clone());
                }
                if is_ffi_file(&resolved) {
                    if ffi.files.get(name) != Some(&resolved) {
                        return Err(format!(
                            "{}: import {{ {name} }} は {} に extern 宣言がありません",
                            path.display(),
                            resolved.display()
                        ));
                    }
                } else {
                    let expected = expected_type_from_path(&resolved)?;
                    if name != &expected {
                        return Err(format!(
                            "{}: import {{ {name} }} は {expected} にしてください",
                            path.display()
                        ));
                    }
                }
            }
        }
    }
    let require_import = |name: &str| {
        if imports.contains(name) {
            Ok(())
        } else {
            Err(format!("{}: {name} を import してください", path.display()))
        }
    };
    if let FileDecl::Extern {
        resources: tags,
        functions,
    } = &unit.decl
    {
        for (_, dec) in tags {
            require_import(&dec.name)?;
        }
        for f in functions {
            for ty in f
                .params
                .iter()
                .map(|p| &p.type_name)
                .chain([&f.return_type_name])
            {
                if let Some((base, args)) = split_angle_type(ty.trim_end_matches('?'))
                    && base == "NativeHandle"
                    && let [tag] = args.as_slice()
                    && !tags.iter().any(|(t, _)| t == tag)
                {
                    require_import(tag)?;
                }
            }
        }
    }
    if let FileDecl::Class(c) = &unit.decl {
        for field in &c.instance_fields {
            if let Some((base, args)) = split_angle_type(field.type_name.trim_end_matches('?'))
                && base == "NativeHandle"
            {
                if !c.type_params.is_empty()
                    || !matches!(
                        (c.kind.clone(), field.type_name.ends_with('?')),
                        (DeclKind::Object, false) | (DeclKind::Class, true)
                    )
                {
                    return Err(format!(
                        "{}: NativeHandle は object、nullable は Lifecycle class の private フィールド専用です",
                        path.display()
                    ));
                }
                if let [tag] = args.as_slice() {
                    require_import(tag)?;
                }
            }
        }
        direct_imports.insert(c.name.clone(), edges);
        let class = classes.get_mut(&c.name).unwrap();
        let mut visible = HashSet::new();
        for exp in module_exports.iter() {
            if exp
                .name
                .split_once('.')
                .is_some_and(|(ns, _)| imports.contains(ns) || ns == c.name)
            {
                visible.insert(exp.name.clone());
                imported_module_bindings.insert(exp.name.clone());
            }
        }
        for (_, init) in &unit.constants {
            super::constants::check_initializer(init, &imports, &c.name)
                .map_err(|e| format!("{}: {e}", canonical.display()))?;
        }
        let enum_names = imports
            .iter()
            .filter(|n| structs.get(*n).is_some_and(StructDecl::is_enum))
            .cloned()
            .collect();
        super::constants::bind_names(class, &visible, &enum_names)
            .map_err(|e| format!("{}: {e}", canonical.display()))?;
    }
    loaded_files.insert(canonical.clone());
    visiting.remove(&canonical);
    Ok(())
}

fn validate_struct_field_type(
    st: &StructDecl,
    field: &StructField,
    di: &ResolvedDi,
) -> Result<(), Diagnostic> {
    validate_spread(st, field)?;
    if field.type_name == "_" {
        return Ok(());
    }
    if st.type_params.contains(&field.type_name) {
        if !field.type_args.is_empty() {
            return Err(Diagnostic::new("型パラメータに型引数は付けられません"));
        }
        return Ok(());
    }
    if matches!(
        field.type_name.as_str(),
        LIST_BUILTIN | MAP_BUILTIN | "Array" | "Slice"
    ) {
        if field.type_name == "Array"
            && !field.nullable
            && matches!(field.type_args.as_slice(), [arg,_] if st.type_params.contains(arg))
        {
            return Ok(());
        }
        let item = match (field.type_name.as_str(), field.type_args.as_slice()) {
            (LIST_BUILTIN, [item]) => Some(item),
            (MAP_BUILTIN, [key, item]) if key == "string" => Some(item),
            _ => None,
        };
        if let Some(item) = item {
            if st.type_params.contains(item) {
                return Ok(());
            }
            if let Some((base, args)) = split_angle_type(item) {
                return validate_struct_application(st, &base, &args, di);
            }
        }
        return struct_field_decl_type(field, di).map(|_| ());
    }
    let template = di.structs.get(&field.type_name);
    if field.type_args.is_empty() && template.is_none_or(|s| s.type_params.is_empty()) {
        return struct_field_decl_type(field, di).map(|_| ());
    }
    validate_struct_application(st, &field.type_name, &field.type_args, di)
}

fn validate_struct_application(
    st: &StructDecl,
    name: &str,
    args: &[String],
    di: &ResolvedDi,
) -> Result<(), Diagnostic> {
    if name == "Array" {
        let mut args = args.to_vec();
        if let Some(item) = args.first_mut()
            && st.type_params.contains(item)
        {
            *item = "u8".into();
        }
        return crate::sem::array::sequence_type(name, &args).map(|_| ());
    }
    let template = di
        .structs
        .get(name)
        .ok_or_else(|| Diagnostic::new(format!("struct `{name}` が見つかりません")))?;
    check_arity(template, args)?;
    for arg in args {
        if arg == "_" || st.type_params.contains(arg) || is_primitive_type(arg) {
            continue;
        }
        if let Some((inner, nested)) = split_angle_type(arg) {
            validate_struct_application(st, &inner, &nested, di)?;
        } else if di
            .structs
            .get(arg)
            .is_none_or(|s| !s.type_params.is_empty())
        {
            return Err(Diagnostic::new(format!("未知の型引数です: `{arg}`")));
        }
    }
    Ok(())
}

fn validate_all_struct_fields(
    structs: &mut HashMap<String, StructDecl>,
    struct_files: &HashMap<String, PathBuf>,
) -> Result<(), String> {
    let di = ResolvedDi {
        parallel: vec![],
        layouts: Default::default(),
        native_releases: Default::default(),
        ownership: Default::default(),
        classes: HashMap::new(),
        views: Default::default(),
        structs: structs
            .clone()
            .into_iter()
            .filter(|(_, s)| !s.is_view)
            .collect(),
        extern_fns: HashMap::new(),
        providers: vec![],
        scope_providers: Default::default(),
        entry_class: ENTRY_CLASS.to_string(),
        entry_method: "run".to_string(),
        decorator_artifacts: DecoratorArtifacts::default(),
        module_globals: HashMap::new(),
        imported_globals: HashMap::new(),
        warnings: vec![],
    };
    let mut instances = HashMap::new();
    for (name, st) in structs.iter_mut() {
        let path = struct_files
            .get(name)
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| name.clone());
        if st.is_enum()
            && (is_primitive_type(name)
                || matches!(
                    name.as_str(),
                    "List"
                        | "Map"
                        | "Array"
                        | "Slice"
                        | "Error"
                        | "void"
                        | "native"
                        | "RoundingMode"
                ))
        {
            return Err(format!("{path}: enum に予約済みの型名 {name} は使えません"));
        }
        let mut seen = HashSet::new();
        for variant in &mut st.variants {
            let at = format!("{path}:{}:{}", variant.span.line, variant.span.column);
            if !seen.insert(&variant.name) {
                return Err(format!("{at}: {name}.{} が重複しています", variant.name));
            }
            if let Some(ty) = &mut variant.payload {
                let actual = crate::sem::generics::concrete_type(
                    &mut instances,
                    &di.structs,
                    ty,
                    &mut HashSet::new(),
                )
                .map_err(|d| format!("{at}: {}", d.message))?;
                if !is_primitive_type(&actual)
                    && !di
                        .structs
                        .get(&actual)
                        .or_else(|| instances.get(&actual))
                        .is_some_and(|d| !d.is_enum())
                {
                    return Err(format!(
                        "{at}: enum の値には基本型または具体的な struct が必要です"
                    ));
                }
                *ty = actual;
            }
        }
        for param in &st.type_params {
            if is_primitive_type(param) || matches!(param.as_str(), LIST_BUILTIN | MAP_BUILTIN) {
                return Err(format!(
                    "{path}: struct {name} の型パラメータに組み込み型 `{param}` は使えません"
                ));
            }
        }
        if st.is_view
            && (!st.type_params.is_empty() || !st.decorators.is_empty() || st.fields.is_empty())
        {
            return Err(format!(
                "{path}: view にはフィールドが必要です。型引数・デコレータは使えません"
            ));
        }
        let mut fields = HashSet::new();
        for field in &mut st.fields {
            if !fields.insert(&field.name) {
                return Err(format!(
                    "{path}: struct {name} のフィールド `{}` が重複しています",
                    field.name
                ));
            }
            let diagnostic = |d: Diagnostic| {
                format!(
                    "{path}: struct {name} のフィールド `{}`: {}",
                    field.name, d.message
                )
            };
            if st.is_view {
                crate::sem::types::view_field_type(&di, field).map_err(diagnostic)?;
                continue;
            }
            validate_struct_field_type(&di.structs[name], field, &di).map_err(diagnostic)?;
            if st.type_params.is_empty()
                && matches!(field.type_name.as_str(), LIST_BUILTIN | MAP_BUILTIN)
                && let Some(item) = field.type_args.last_mut()
                && let Some((base, args)) = split_angle_type(item)
            {
                let Some(decl) = di.structs.get(&base) else {
                    return Err(diagnostic(Diagnostic::new(
                        "コレクションの要素には具体的な struct を指定してください",
                    )));
                };
                *item = ensure_monomorph_in_map(&mut instances, &di.structs, decl, &args)
                    .map_err(diagnostic)?;
            }
            // 非ジェネリック struct の Box<int> などは `new` を待たず具体化する。
            if st.type_params.is_empty()
                && !field.type_args.is_empty()
                && !matches!(
                    field.type_name.as_str(),
                    LIST_BUILTIN | MAP_BUILTIN | "Array" | "Slice"
                )
            {
                field.type_name = ensure_monomorph_in_map(
                    &mut instances,
                    &di.structs,
                    &di.structs[&field.type_name],
                    &field.type_args,
                )
                .map_err(diagnostic)?;
                field.type_args.clear();
            }
        }
    }
    structs.extend(instances);
    let mut checked = HashSet::new();
    let mut active = HashSet::new();
    for st in structs.values() {
        check_struct_cycles(st, structs, &mut active, &mut checked)?;
    }
    Ok(())
}

// struct は値として埋め込まれるため、単態化後も含めサイズが有限である必要がある。
fn check_struct_cycles<'a>(
    st: &'a StructDecl,
    structs: &'a HashMap<String, StructDecl>,
    active: &mut HashSet<&'a str>,
    checked: &mut HashSet<&'a str>,
) -> Result<(), String> {
    if checked.contains(st.name.as_str()) {
        return Ok(());
    }
    if !active.insert(&st.name) {
        return Err(format!("struct `{}` のフィールドに循環があります", st.name));
    }
    for v in &st.variants {
        if let Some(inner) = v.payload.as_ref().and_then(|t| structs.get(t)) {
            check_struct_cycles(inner, structs, active, checked)?;
        }
    }
    for field in &st.fields {
        if !st.type_params.contains(&field.type_name) {
            if let Some(nested) = structs.get(&field.type_name) {
                check_struct_cycles(nested, structs, active, checked)?;
            }
        }
    }
    active.remove(st.name.as_str());
    checked.insert(&st.name);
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

fn import_error(from: &Path, import: &str, error: String) -> String {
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

fn resolve_import_path(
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

fn validate_ctor_dependencies(
    classes: &HashMap<String, ClassDecl>,
    class_files: &HashMap<String, PathBuf>,
    structs: &HashMap<String, StructDecl>,
) -> Result<(), String> {
    for (owner, class) in classes {
        if class.kind != DeclKind::Class {
            continue;
        }
        let from = class_files
            .get(owner)
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| owner.clone());
        for param in &class.ctor_params {
            let from = param
                .span
                .map(|s| format!("{from}:{}:{}", s.line, s.column))
                .unwrap_or_else(|| from.clone());
            if crate::sem::decorators::is_decorator_definition_class(class) {
                if !matches!(
                    param.type_name.as_str(),
                    "string" | "double" | "int" | "boolean" | "ClassRef" | "MethodRef"
                ) {
                    return Err(format!(
                        "{from}: デコレータ定義 class の ctor は string / double / int / boolean / ClassRef / MethodRef のみです（いま: `{}`）",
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
            if let Some(dep) = classes.get(&param.type_name) {
                match dep.kind {
                    DeclKind::Class => continue,
                    DeclKind::Object => {
                        return Err(format!(
                            "{from}: object {} は DI で共有できません。new で生成してください",
                            dep.name
                        ));
                    }
                    DeclKind::Namespace => {
                        return Err(format!(
                            "{from}: namespace {} は ctor に注入できません（依存注入は class のみ）",
                            dep.name
                        ));
                    }
                }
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
