//! コンパイル時 DI 解決（`App` エントリ・ctor の推移閉包）。

mod application;
mod dependencies;
mod runtime_externs;
mod runtime_usage;
mod scopes;

use dependencies::{closure_from_entry, topo_sort_providers, validate_scope_dependencies};

pub use dependencies::provider_order;
use runtime_externs::inject_runtime_externs;
pub(crate) use runtime_usage::class_uses_pg;
use runtime_usage::program_uses_string_eq;
pub use runtime_usage::{program_uses_builtin_map, program_uses_list, program_uses_pg};

use std::collections::{BTreeMap, HashMap, HashSet};

use crate::ast::{
    Block, ClassDecl, DeclKind, Expr, FunctionAst, MethodParam, Program, Stmt, StructDecl, TopLevel,
};
use crate::diagnostic::Diagnostic;
use crate::naming::class_to_kebab_stem;
use crate::sem::builtin::{
    LIST_BUILTIN, MAP_BUILTIN, PG_CONNECTION_BUILTIN, synthetic_list_class, synthetic_map_class,
    synthetic_pg_connection_class, synthetic_point_struct,
};
use crate::sem::decorators::{
    DecoratorArtifacts, process_decorators, transactional::validate_transactional_requires_pg,
    validate_http_after_resolve,
};

const ENTRY_CLASS: &str = "App";
const ENTRY_METHOD: &str = "run";

#[derive(Debug, Clone)]
pub struct ResolvedDi {
    pub parallel: Vec<super::parallel::Operation>,
    pub layouts: crate::layout::Layouts,
    pub native_releases: HashMap<String, String>,
    pub ownership: crate::ownership::Plan,
    pub classes: HashMap<String, ClassDecl>,
    pub views: HashMap<String, StructDecl>,
    pub structs: HashMap<String, StructDecl>,
    pub extern_fns: HashMap<String, FunctionAst>,
    pub providers: Vec<String>,
    /// Boundary kind → per-opening providers, dependencies first. Never part of the app arena.
    pub scope_providers: BTreeMap<String, Vec<String>>,
    pub entry_class: String,
    pub entry_method: String,
    /// compile-time decorator handler の成果物（HTTP ルートなど）。
    pub decorator_artifacts: DecoratorArtifacts,
    /// コンパイル時に展開したモジュール定数と型引数。
    pub module_globals: HashMap<String, crate::sem::namespace::Expansion>,
    /// import されたモジュール定数（メソッド内の `users` 参照用）。
    pub imported_globals: std::collections::HashMap<String, crate::sem::types::ValType>,
    pub warnings: Vec<Diagnostic>,
}

pub fn resolve(program: &Program) -> Result<ResolvedDi, String> {
    let mut classes = HashMap::new();
    let mut structs = HashMap::new();
    let mut extern_fns = HashMap::new();

    for item in &program.items {
        match item {
            TopLevel::Class(c) => {
                if classes.contains_key(&c.name) {
                    return Err(format!("クラス名が重複しています: {}", c.name));
                }
                classes.insert(c.name.clone(), c.clone());
            }
            TopLevel::Struct(s) | TopLevel::Enum(s) => {
                if structs.contains_key(&s.name) {
                    return Err(format!("struct 名が重複しています: {}", s.name));
                }
                structs.insert(s.name.clone(), s.clone());
            }
            TopLevel::Function(f) => {
                if !f.is_extern {
                    return Err(format!(
                        "トップレベル関数 `{}` は MVP では extern のみです",
                        f.name
                    ));
                }
                if matches!(
                    f.name.as_str(),
                    "cCopy" | "cCopyOwned" | "cCopyBytes" | "cByteAt" | "cStrings"
                ) || f.c_abi
                    && (crate::Numeric::named(&f.name).is_some()
                        || matches!(
                            f.name.as_str(),
                            "main" | "naxus_string_dup" | "naxus_c_copy" | "naxus_c_str"
                        ))
                {
                    return Err(format!("予約済みの extern 名です: {}", f.name));
                }
                if extern_fns.contains_key(&f.name) {
                    return Err(format!("extern 関数名が重複しています: {}", f.name));
                }
                extern_fns.insert(f.name.clone(), f.clone());
            }
        }
    }

    if classes.contains_key("Error") || structs.contains_key("Error") {
        return Err("Error は送出エラーの借用に使う組み込み型です".into());
    }
    // Views have no owning representation, including inside a namespace or DI provider.
    let (views, mut structs): (HashMap<_, _>, HashMap<_, _>) =
        structs.into_iter().partition(|(_, s)| s.is_view);
    let definitions = super::decorators::collect_definitions(&classes)?;
    let server = application::expand(&mut classes, &definitions, program)?;
    let policies = super::decorators::class_rules::expand(
        &mut classes,
        &structs,
        &program.direct_imports,
        &definitions,
    )?;
    for class in classes.values_mut() {
        super::overload::prepare(class)?;
    }
    let requirements = super::effects::extract(&mut classes)?;
    let app = classes
        .get(ENTRY_CLASS)
        .ok_or_else(|| format!("{ENTRY_CLASS} クラスが必要です"))?;
    if !method_exists(app, ENTRY_METHOD) {
        return Err(format!("class {ENTRY_CLASS} に run() が必要です"));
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
    if classes.contains_key(PG_CONNECTION_BUILTIN) {
        return Err(format!(
            "class {PG_CONNECTION_BUILTIN} は組み込みです（ユーザー定義の class {PG_CONNECTION_BUILTIN} は書けません）"
        ));
    }
    // ClassRef はソースで宣言された型を指し、後から足す合成 class は参照しない。
    let (mut decorator_artifacts, warnings) =
        process_decorators(&definitions, &policies, &classes, &structs)?;
    decorator_artifacts.requirements = requirements;
    // Include composed dependencies, but exclude the internal HTTP router field.
    policies.check(&classes, &decorator_artifacts, scopes::references)?;
    crate::sem::decorators::http::bind_routers(&mut classes, &decorator_artifacts)?;
    if let Some(name) = &server {
        decorator_artifacts.allocation_errors = true;
        decorator_artifacts.server = server.clone();
        let mut routes = HashSet::new();
        let table = decorator_artifacts
            .http_routes
            .get(name)
            .ok_or("HTTP ルートが見つかりません")?;
        for r in table {
            if !routes.insert((&r.http_method, &r.path)) {
                return Err(format!(
                    "ルートが重複しています: {} {}",
                    r.http_method, r.path
                ));
            }
        }
        for dep in closure_from_entry("App", &classes)? {
            let c = &classes[&dep];
            let scoped = decorator_artifacts.class_scopes.contains_key(&dep);
            if scoped && decorator_artifacts.lifecycle.contains_key(&dep) {
                return Err(format!(
                    "{dep}: HTTP の子スコープに共有 Lifecycle は指定できません"
                ));
            }
            for m in &c.methods {
                let mut kv = false;
                crate::visit::walk_stmts(&m.body.stmts, &mut |e| {
                    kv |= matches!(e,Expr::Variable{name,..} if name=="Kv");
                });
                if kv {
                    return Err(format!("{dep}: 並列 HTTP から共有 Kv を操作できません"));
                }
            }
            if c.instance_fields
                .iter()
                .any(|p| !scoped || !matches!(p.type_name.as_str(), "int" | "double" | "boolean"))
            {
                return Err(format!(
                    "{dep}: 並列 HTTP で共有できない可変フィールドです。要求ごとのスコープを使用してください"
                ));
            }
        }
    }
    validate_scope_dependencies(
        &classes,
        &decorator_artifacts.class_scopes,
        server.as_deref(),
    )?;
    if program_uses_builtin_map(&program, &classes) {
        classes.insert(MAP_BUILTIN.to_string(), synthetic_map_class());
        if !structs.contains_key("Point") {
            structs.insert("Point".to_string(), synthetic_point_struct());
        }
    }
    if program_uses_list(&program) {
        classes.insert(LIST_BUILTIN.to_string(), synthetic_list_class());
    }
    if program_uses_pg(&program, &classes) {
        classes.insert(
            PG_CONNECTION_BUILTIN.to_string(),
            synthetic_pg_connection_class(),
        );

        inject_runtime_externs(&mut extern_fns);
    }
    if program_uses_builtin_map(&program, &classes) || program_uses_string_eq(&program, &classes) {
        inject_runtime_externs(&mut extern_fns);
    }

    let mut providers = closure_from_entry(ENTRY_CLASS, &classes)?;
    if classes.contains_key(PG_CONNECTION_BUILTIN)
        && classes.contains_key("LegacyPg")
        && !providers.iter().any(|n| n == "LegacyPg")
    {
        providers.push("LegacyPg".into());
    }
    let scope_providers = scopes::plan(
        &mut providers,
        &decorator_artifacts.class_scopes,
        &classes,
        &mut decorator_artifacts.http_handlers,
    )?;
    for name in providers.iter().chain(scope_providers.values().flatten()) {
        if classes[name].kind != DeclKind::Class {
            return Err(format!("{name} は DI で共有できません（class のみ）"));
        }
    }
    topo_sort_providers(&providers, &classes)?;

    let constructors = crate::sem::namespace::Constructors::check(&classes, &structs)?;
    let mut module_globals = HashMap::new();
    let mut imported_globals = HashMap::new();
    for export in &program.module_exports {
        let value = constructors
            .expand(&export.init, &mut structs)
            .map_err(|e| format!("{}: {}: {e}", export.source.display(), export.name))?;
        if program.imported_module_bindings.contains(&export.name) {
            let ty = crate::sem::types::ValType::Struct(value.descriptor.clone());
            imported_globals.insert(export.name.clone(), ty);
        }
        module_globals.insert(export.name.clone(), value);
    }
    if !decorator_artifacts.http_routes.is_empty() {
        inject_runtime_externs(&mut extern_fns);
    }
    decorator_artifacts.allocation_errors |= extern_fns.values().any(|f| f.c_abi);
    let di = ResolvedDi {
        parallel: Vec::new(),
        views,
        layouts: Default::default(),
        native_releases: super::decorators::native_releases(program, &definitions, &classes)?,
        ownership: Default::default(),
        classes,
        structs,
        extern_fns,
        providers,
        scope_providers,
        entry_class: ENTRY_CLASS.to_string(),
        entry_method: ENTRY_METHOD.to_string(),
        decorator_artifacts,
        module_globals,
        imported_globals,
        warnings,
    };
    for item in &program.items {
        if let TopLevel::Function(f) = item {
            crate::extern_return_type(&di, f).map_err(|d| format!("{}: {d}", f.name))?;
            crate::extern_param_types(&di, f).map_err(|d| format!("{}: {d}", f.name))?;
        }
    }
    for class in di.classes.values() {
        for field in &class.instance_fields {
            if let Some(tag) = super::ffi::slot(&field.type_name) {
                if !di.decorator_artifacts.lifecycle.contains_key(&class.name)
                    || !di.providers.contains(&class.name)
                    || !di
                        .native_releases
                        .get(tag)
                        .and_then(|r| di.extern_fns.get(r))
                        .is_some_and(|f| f.c_abi)
                {
                    return Err(format!(
                        "{}.{}: nullable NativeHandle には共有 @Lifecycle と C 解放関数が必要です",
                        class.name, field.name
                    ));
                }
            }
        }
    }
    for (name, (open, close)) in &di.decorator_artifacts.lifecycle {
        for op in [open, close] {
            let m = di.classes[name]
                .methods
                .iter()
                .find(|m| m.name == *op)
                .ok_or_else(|| format!("class {name}: lifecycle {op} がありません"))?;
            if !m.params.is_empty()
                || !m.type_params.is_empty()
                || !matches!(
                    crate::method_return_type(&di, name, op).map_err(|d| d.to_string())?,
                    crate::ValType::Double | crate::ValType::Void
                )
            {
                return Err(format!(
                    "class {name}: lifecycle {op} は引数なしの void / double です"
                ));
            }
        }
    }
    validate_http_after_resolve(&di, &di.decorator_artifacts)?;
    validate_transactional_requires_pg(&di.providers, &di.decorator_artifacts)?;
    Ok(di)
}

fn method_exists(class: &ClassDecl, method: &str) -> bool {
    class.methods.iter().any(|m| m.name == method)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::load::load_program;
    use std::path::PathBuf;

    #[test]
    fn resolve_examples_layout() {
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../examples/main.nx");
        let prog = load_program(&root).expect("load");
        let di = resolve(&prog).expect("di");
        assert_eq!(di.entry_class, "App");
        assert_eq!(di.providers, vec!["GreetingService", "App"]);
    }
}
