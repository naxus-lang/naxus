//! `main.nx` エントリから import をたどって `Program` を組み立てる。

mod constructor;
mod graph;
mod imports;
mod parallel;
mod structs;

pub use parallel::{MAX_PARSE_JOBS, Work, load_parallel, load_parallel_detailed};

use constructor::validate_ctor_dependencies;
#[cfg(feature = "editor")]
pub(crate) use imports::find_repo_subdir;
pub(crate) use imports::{expand_official, is_official_source};
use imports::{
    expected_type_from_path, import_error, is_ffi_file, resolve_import_path,
    validate_type_name_for_file,
};
pub use imports::{import_files, sdk_root};
use structs::validate_all_struct_fields;

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};

use crate::ast::{
    ClassDecl, DeclKind, FileDecl, FunctionAst, ModuleExport, Program, StructDecl, StructField,
    TopLevel,
};
use crate::diagnostic::Diagnostic;
use crate::naming::{class_to_kebab_stem, kebab_stem_to_class};
use crate::parser::{ParseError, Parser, parse_source_file};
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
    transfers: HashSet<String>,
}

pub fn load_program(entry: &Path) -> Result<Program, String> {
    load_with(entry, &mut DefaultLoader)
}

/// Structured parse failures retain their file and scalar column until display.
/// The old loader hooks can still report a formatted message.
#[derive(Debug)]
pub enum LoadError {
    Parse(PathBuf, ParseError),
    Message(String),
}

impl From<String> for LoadError {
    fn from(message: String) -> Self {
        Self::Message(message)
    }
}

impl LoadError {
    pub fn diagnostic(self) -> Diagnostic {
        match self {
            Self::Message(message) => Diagnostic::from_loader(message),
            Self::Parse(path, error) => {
                Diagnostic::new(error.message)
                    .in_file(path)
                    .at(crate::ast::SourceSpan {
                        line: error.line as u32,
                        column: error.column as u32,
                    })
            }
        }
    }

    fn legacy(self) -> String {
        match self {
            Self::Message(message) => message,
            Self::Parse(path, error) => {
                format!("{}:{}: {}", path.display(), error.line, error.message)
            }
        }
    }
}

pub fn load_program_detailed(entry: &Path) -> Result<Program, LoadError> {
    load_with_detailed(entry, &mut DefaultLoader)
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
    /// Existing loaders that override load_source or parse keep their behavior.
    fn load_source_detailed(&mut self, path: &Path) -> Result<crate::ast::SourceFile, LoadError> {
        self.load_source(path).map_err(LoadError::Message)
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
impl SourceLoader for DefaultLoader {
    fn load_source_detailed(&mut self, path: &Path) -> Result<crate::ast::SourceFile, LoadError> {
        let text = self
            .read(path)
            .map_err(|_| format!("ファイルを読めません: {}", path.display()))?;
        Parser::new(&text)
            .and_then(|mut p| p.parse_source_file())
            .map_err(|e| LoadError::Parse(path.to_owned(), e))
    }
}

pub fn load_with(entry: &Path, loader: &mut dyn SourceLoader) -> Result<Program, String> {
    load_with_detailed(entry, loader).map_err(LoadError::legacy)
}

pub fn load_with_detailed(
    entry: &Path,
    loader: &mut dyn SourceLoader,
) -> Result<Program, LoadError> {
    let entry = entry
        .canonicalize()
        .map_err(|_| format!("入力を解決できません: {}", entry.display()))?;
    if entry.file_name().and_then(|s| s.to_str()) != Some(ENTRY_FILE)
        && loader.test_entry() != Some(entry.as_path())
    {
        return Err(format!(
            "エントリは {ENTRY_FILE} にしてください（指定: {}）",
            entry.display()
        )
        .into());
    }

    let mut graph = ImportGraph::default();
    graph.visit(loader, &entry)?;
    if graph.classes.values().any(crate::di::class_uses_pg) {
        let path = "@naxus/db/legacy-pg.nx";
        let file = resolve_import_path(&entry, path, false)?;
        loader.imported(&entry, path, false, std::slice::from_ref(&file));

        graph.visit(loader, &file)?;
    }
    graph.finish()
}

#[derive(Default)]
struct ImportGraph {
    direct_imports: HashMap<String, Vec<String>>,
    classes: HashMap<String, ClassDecl>,
    structs: HashMap<String, StructDecl>,
    ffi: Externs,
    class_files: HashMap<String, PathBuf>,
    struct_files: HashMap<String, PathBuf>,
    module_exports: Vec<ModuleExport>,
    imported_module_bindings: HashSet<String>,
    visiting: HashSet<PathBuf>,
    loaded_files: HashSet<PathBuf>,
}

impl ImportGraph {
    fn finish(self) -> Result<Program, LoadError> {
        let ImportGraph {
            mut structs,
            classes,
            class_files,
            struct_files,
            ffi,
            module_exports,
            imported_module_bindings,
            direct_imports,
            ..
        } = self;
        for name in ffi.resources.keys() {
            if classes.contains_key(name)
                || structs.contains_key(name)
                || is_primitive_type(name)
                || matches!(
                    name.as_str(),
                    "native"
                        | "void"
                        | "Error"
                        | "List"
                        | "Map"
                        | "Array"
                        | "Slice"
                        | "NativeHandle"
                )
            {
                return Err(format!("extern type {name} は既存の型と重複しています").into());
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
                return Err(format!("{name} は組み込みの型名です").into());
            }
        }
        if classes.contains_key(MAP_BUILTIN) {
            return Err(format!(
            "class {MAP_BUILTIN} は組み込みです（ユーザー定義の class {MAP_BUILTIN} は書けません）"
        )
        .into());
        }
        if classes.contains_key(LIST_BUILTIN) {
            return Err(format!(
            "class {LIST_BUILTIN} は組み込みです（ユーザー定義の class {LIST_BUILTIN} は書けません）"
        ).into());
        }

        validate_all_struct_fields(&mut structs, &struct_files)?;
        validate_ctor_dependencies(&classes, &class_files, &structs)?;

        let app = classes
            .get(ENTRY_CLASS)
            .filter(|app| app.kind == DeclKind::Class)
            .ok_or_else(|| format!("{ENTRY_FILE} に class {ENTRY_CLASS} が必要です"))?;

        if !app.methods.iter().any(|m| m.name == "run") {
            return Err(format!("class {ENTRY_CLASS} に run() が必要です").into());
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
}
fn top_level_name(item: &TopLevel) -> &str {
    match item {
        TopLevel::Class(c) => &c.name,
        TopLevel::Struct(s) | TopLevel::Enum(s) => &s.name,
        TopLevel::Function(f) => &f.name,
    }
}
