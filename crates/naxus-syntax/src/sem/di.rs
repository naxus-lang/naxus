//! コンパイル時 DI 解決（`App` エントリ・ctor の推移閉包）。

mod application;
mod scopes;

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

/// 生成入口からの到達性に関係なく、import された宣言の辺を検査する。
fn validate_scope_dependencies(
    classes: &HashMap<String, ClassDecl>,
    scopes: &HashMap<String, String>,
    server: Option<&str>,
) -> Result<(), String> {
    if scopes.is_empty() {
        return Ok(());
    }
    if let Some(scope) = scopes.get(ENTRY_CLASS) {
        return Err(format!(
            "class {ENTRY_CLASS} はアプリ共有です。@Scoped({scope}) は指定できません"
        ));
    }
    for class in classes.values() {
        if crate::sem::decorators::is_decorator_definition_class(class) {
            continue; // 定義 class の ctor は DI でなくデコレータ引数のスキーマ。
        }
        let owner_scope = scopes.get(&class.name);
        for param in &class.ctor_params {
            let Some(dep_scope) = scopes.get(&param.type_name) else {
                continue;
            };
            if server == Some(class.name.as_str())
                && matches!(
                    dep_scope.as_str(),
                    "HttpRequestScope" | "HttpConnectionScope"
                )
            {
                continue;
            }
            if owner_scope != Some(dep_scope) {
                let owner_scope = owner_scope.map(String::as_str).unwrap_or("アプリ共有");
                return Err(class.locate(param.span,format!(
                    "DI スコープ違反: {} ({owner_scope}) → {} ({dep_scope})。コンストラクタ引数 `{}` は同じスコープまたは親のインスタンスだけを保持できます",
                    class.name, param.type_name, param.name
                )));
            }
        }
    }
    Ok(())
}

/// `App` から ctor で辿れるクラス名（`App` 含む）。
fn closure_from_entry(
    entry: &str,
    classes: &HashMap<String, ClassDecl>,
) -> Result<Vec<String>, String> {
    let mut stack = Vec::new();
    let mut done = HashSet::new();
    let mut order = Vec::new();

    visit(entry, classes, &mut stack, &mut done, &mut order)?;
    Ok(order)
}

fn visit(
    name: &str,
    classes: &HashMap<String, ClassDecl>,
    stack: &mut Vec<String>,
    done: &mut HashSet<String>,
    order: &mut Vec<String>,
) -> Result<(), String> {
    if done.contains(name) {
        return Ok(());
    }
    if let Some(pos) = stack.iter().position(|s| s == name) {
        let mut cycle: Vec<String> = stack[pos..].to_vec();
        cycle.push(name.to_string());
        return Err(format!("DI グラフに循環があります: {}", cycle.join(" → ")));
    }
    stack.push(name.to_string());
    let class = classes
        .get(name)
        .ok_or_else(|| format!("クラスが見つかりません: {name}"))?;
    for dep in &class.ctor_params {
        if dep.type_name == crate::sem::types::PRIMITIVE_NATIVE {
            continue;
        }
        if !classes.contains_key(&dep.type_name) {
            let stem = class_to_kebab_stem(&dep.type_name);
            return Err(format!(
                "class {name}: コンストラクタの型 {ty} が見つかりません（`import {{ {ty} }} from './{stem}.nx';` を確認してください）",
                ty = dep.type_name
            ));
        }
        visit(&dep.type_name, classes, stack, done, order)?;
    }
    stack.pop();
    done.insert(name.to_string());
    order.push(name.to_string());
    Ok(())
}

pub fn provider_order(
    providers: &[String],
    classes: &HashMap<String, ClassDecl>,
) -> Result<Vec<String>, String> {
    let set: HashSet<_> = providers.iter().cloned().collect();
    let mut stack = Vec::new();
    let mut done = HashSet::new();
    let mut order = Vec::new();

    fn visit_prov(
        name: &str,
        classes: &HashMap<String, ClassDecl>,
        set: &HashSet<String>,
        stack: &mut Vec<String>,
        done: &mut HashSet<String>,
        order: &mut Vec<String>,
    ) -> Result<(), String> {
        if done.contains(name) {
            return Ok(());
        }
        if let Some(pos) = stack.iter().position(|s| s == name) {
            let mut cycle: Vec<String> = stack[pos..].to_vec();
            cycle.push(name.to_string());
            return Err(format!("DI グラフに循環があります: {}", cycle.join(" → ")));
        }
        stack.push(name.to_string());
        let class = classes
            .get(name)
            .ok_or_else(|| format!("クラスが見つかりません: {name}"))?;
        for dep in &class.ctor_params {
            if set.contains(&dep.type_name) {
                visit_prov(&dep.type_name, classes, set, stack, done, order)?;
            }
        }
        stack.pop();
        done.insert(name.to_string());
        order.push(name.to_string());
        Ok(())
    }

    for p in providers {
        visit_prov(p, classes, &set, &mut stack, &mut done, &mut order)?;
    }
    Ok(order)
}

fn topo_sort_providers(
    providers: &[String],
    classes: &HashMap<String, ClassDecl>,
) -> Result<(), String> {
    provider_order(providers, classes).map(|_| ())
}

fn method_exists(class: &ClassDecl, method: &str) -> bool {
    class.methods.iter().any(|m| m.name == method)
}

pub fn program_uses_pg(program: &Program, classes: &HashMap<String, ClassDecl>) -> bool {
    for item in &program.items {
        if let TopLevel::Class(c) = item {
            if class_uses_pg(c) {
                return true;
            }
        }
    }
    for class in classes.values() {
        if class_uses_pg(class) {
            return true;
        }
    }
    false
}

pub(crate) fn class_uses_pg(class: &ClassDecl) -> bool {
    for m in &class.methods {
        if m.params
            .iter()
            .any(|p| p.type_name == PG_CONNECTION_BUILTIN)
        {
            return true;
        }
        if block_uses_pg(&m.body) {
            return true;
        }
    }
    false
}

fn block_uses_pg(block: &Block) -> bool {
    for stmt in &block.stmts {
        if stmt_uses_pg(stmt) {
            return true;
        }
    }
    false
}

fn stmt_uses_pg(stmt: &Stmt) -> bool {
    match stmt {
        Stmt::Match { subject, arms } => {
            expr_uses_pg(subject) || arms.iter().any(|arm| block_uses_pg(&arm.body))
        }
        Stmt::Let { init, .. } => init.as_ref().is_some_and(expr_uses_pg),
        Stmt::SetField { value: e, .. } | Stmt::Throw(e) | Stmt::Return(e) | Stmt::Expr(e) => {
            expr_uses_pg(e)
        }
        Stmt::If {
            cond,
            then_branch,
            else_branch,
        } => {
            expr_uses_pg(cond)
                || block_uses_pg(then_branch)
                || else_branch.as_ref().is_some_and(|b| block_uses_pg(b))
        }
        Stmt::For {
            init,
            cond,
            step,
            body,
        } => {
            init.as_ref().is_some_and(|s| stmt_uses_pg(s.as_ref()))
                || cond.as_ref().is_some_and(expr_uses_pg)
                || step.as_ref().is_some_and(expr_uses_pg)
                || block_uses_pg(body)
        }
        Stmt::WithScope { body: b, .. } | Stmt::Block(b) => block_uses_pg(b),
    }
}

fn expr_uses_pg(expr: &Expr) -> bool {
    match expr {
        Expr::Arrow { .. } => false,
        Expr::Variant { args, .. } => args.iter().flatten().any(expr_uses_pg),
        Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        } => {
            if let Expr::Variable { name, .. } = receiver.as_ref() {
                if name == PG_CONNECTION_BUILTIN {
                    return method.as_str() == "open";
                }
            }
            expr_uses_pg(receiver) || args.iter().any(expr_uses_pg)
        }
        Expr::Call { args, .. } => args.iter().any(expr_uses_pg),
        Expr::Binary { left, right, .. } => expr_uses_pg(left) || expr_uses_pg(right),
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => expr_uses_pg(cond) || expr_uses_pg(then_expr) || expr_uses_pg(else_expr),
        Expr::Field { object, .. } => expr_uses_pg(object),
        Expr::Index { object, index } => expr_uses_pg(object) || expr_uses_pg(index),
        Expr::IndexAssign {
            object,
            index,
            value,
        } => expr_uses_pg(object) || expr_uses_pg(index) || expr_uses_pg(value),
        Expr::Assign { value, .. } => expr_uses_pg(value),
        Expr::New {
            entries,
            struct_fields,
            ..
        } => {
            entries
                .iter()
                .any(|(a, b)| expr_uses_pg(a) || expr_uses_pg(b))
                || struct_fields.iter().any(|(_, e)| expr_uses_pg(e))
        }
        Expr::AnonStructLit { fields } => fields.iter().any(|(_, e)| expr_uses_pg(e)),
        Expr::StructLit { fields, .. } => fields.iter().any(|(_, e)| expr_uses_pg(e)),
        Expr::ArrayLit { elements } => elements.iter().any(expr_uses_pg),
        Expr::Variable { .. }
        | Expr::This
        | Expr::Number(_)
        | Expr::Int(_)
        | Expr::Bool(_)
        | Expr::Null
        | Expr::String(_) => false,
    }
}

pub fn program_uses_list(program: &Program) -> bool {
    for item in &program.items {
        match item {
            TopLevel::Struct(st) | TopLevel::Enum(st) => {
                for f in &st.fields {
                    if f.type_name == LIST_BUILTIN {
                        return true;
                    }
                }
            }
            TopLevel::Class(class) => {
                for m in &class.methods {
                    if m.params.iter().any(|p| p.type_name.starts_with("List<"))
                        || m.return_type_name
                            .as_deref()
                            .is_some_and(|t| t.starts_with("List<"))
                        || block_uses_list(&m.body)
                    {
                        return true;
                    }
                }
            }
            TopLevel::Function(_) => {}
        }
    }
    false
}

fn block_uses_list(block: &Block) -> bool {
    for stmt in &block.stmts {
        match stmt {
            Stmt::Match { subject, arms } => {
                if expr_uses_list(subject) || arms.iter().any(|arm| block_uses_list(&arm.body)) {
                    return true;
                }
            }
            Stmt::Let { init, .. } => {
                if init.as_ref().is_some_and(expr_uses_list) {
                    return true;
                }
            }
            Stmt::SetField { value: e, .. } | Stmt::Throw(e) | Stmt::Return(e) | Stmt::Expr(e) => {
                if expr_uses_list(e) {
                    return true;
                }
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                if expr_uses_list(cond)
                    || block_uses_list(then_branch)
                    || else_branch.as_ref().is_some_and(|b| block_uses_list(b))
                {
                    return true;
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => {
                if init.as_ref().is_some_and(|s| stmt_uses_map_init(s))
                    || cond.as_ref().is_some_and(expr_uses_list)
                    || step.as_ref().is_some_and(expr_uses_list)
                    || block_uses_list(body)
                {
                    return true;
                }
            }
            Stmt::WithScope { body: b, .. } | Stmt::Block(b) => {
                if block_uses_list(b) {
                    return true;
                }
            }
        }
    }
    false
}

fn expr_uses_list(expr: &Expr) -> bool {
    match expr {
        Expr::Variant { args, .. } => args.iter().flatten().any(expr_uses_list),
        Expr::MethodCall {
            receiver, method, ..
        } => {
            method == "length"
                || method == "add"
                || method == "reserve"
                || method == "remove"
                || method == "pop"
                || method == "at"
                || expr_uses_list(receiver)
        }
        Expr::Call { args, .. } => args.iter().any(expr_uses_list),
        Expr::Binary { left, right, .. } => expr_uses_list(left) || expr_uses_list(right),
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => expr_uses_list(cond) || expr_uses_list(then_expr) || expr_uses_list(else_expr),
        Expr::Field { object, .. } => expr_uses_list(object),
        Expr::Index { object, index } => expr_uses_list(object) || expr_uses_list(index),
        Expr::IndexAssign {
            object,
            index,
            value,
        } => expr_uses_list(object) || expr_uses_list(index) || expr_uses_list(value),
        Expr::Assign { value, .. } => expr_uses_list(value),
        Expr::StructLit { fields, .. } => fields.iter().any(|(_, e)| expr_uses_list(e)),
        Expr::New {
            entries,
            struct_fields,
            type_name,
            ..
        } => {
            type_name == LIST_BUILTIN
                || entries
                    .iter()
                    .any(|(a, b)| expr_uses_list(a) || expr_uses_list(b))
                || struct_fields.iter().any(|(_, e)| expr_uses_list(e))
        }
        _ => false,
    }
}

pub fn program_uses_builtin_map(
    program: &Program,
    classes: &std::collections::HashMap<String, ClassDecl>,
) -> bool {
    for item in &program.items {
        if let TopLevel::Struct(st) = item {
            for f in &st.fields {
                if f.type_name == MAP_BUILTIN {
                    return true;
                }
            }
        }
        let TopLevel::Class(class) = item else {
            continue;
        };
        for p in &class.ctor_params {
            if p.type_name == MAP_BUILTIN {
                return true;
            }
        }
        for method in &class.methods {
            if block_uses_map(&method.body) {
                return true;
            }
        }
    }
    let _ = classes;
    false
}

fn block_uses_map(block: &Block) -> bool {
    for stmt in &block.stmts {
        match stmt {
            Stmt::Match { subject, arms } => {
                if expr_uses_map(subject) || arms.iter().any(|arm| block_uses_map(&arm.body)) {
                    return true;
                }
            }
            Stmt::Let { init, .. } => {
                if init.as_ref().is_some_and(expr_uses_map) {
                    return true;
                }
            }
            Stmt::SetField { value: e, .. } | Stmt::Throw(e) | Stmt::Return(e) | Stmt::Expr(e) => {
                if expr_uses_map(e) {
                    return true;
                }
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => {
                if expr_uses_map(cond)
                    || block_uses_map(then_branch)
                    || else_branch.as_ref().is_some_and(|b| block_uses_map(b))
                {
                    return true;
                }
            }
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => {
                if init.as_ref().is_some_and(|s| stmt_uses_map_init(s))
                    || cond.as_ref().is_some_and(expr_uses_map)
                    || step.as_ref().is_some_and(expr_uses_map)
                    || block_uses_map(body)
                {
                    return true;
                }
            }
            Stmt::WithScope { body: b, .. } | Stmt::Block(b) => {
                if block_uses_map(b) {
                    return true;
                }
            }
        }
    }
    false
}

fn stmt_uses_map_init(stmt: &Stmt) -> bool {
    match stmt {
        Stmt::Let { init, .. } => init.as_ref().is_some_and(expr_uses_map),
        _ => false,
    }
}

fn expr_uses_map(expr: &Expr) -> bool {
    match expr {
        Expr::Arrow { .. } => false,
        Expr::Variant { args, .. } => args.iter().flatten().any(expr_uses_map),
        Expr::New { type_name, .. } => type_name == MAP_BUILTIN,
        Expr::AnonStructLit { .. } => false,
        Expr::Call { args, .. } => args.iter().any(expr_uses_map),
        Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        } => {
            if let Expr::Variable { name, .. } = receiver.as_ref() {
                if name == "Http" && method == "parseQuery" {
                    return true;
                }
            }
            expr_uses_map(receiver) || args.iter().any(expr_uses_map)
        }
        Expr::Binary { left, right, .. } => expr_uses_map(left) || expr_uses_map(right),
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => expr_uses_map(cond) || expr_uses_map(then_expr) || expr_uses_map(else_expr),
        Expr::Field { object, .. } => expr_uses_map(object),
        Expr::Index { object, index } => expr_uses_map(object) || expr_uses_map(index),
        Expr::IndexAssign {
            object,
            index,
            value,
        } => expr_uses_map(object) || expr_uses_map(index) || expr_uses_map(value),
        Expr::Assign { value, .. } => expr_uses_map(value),
        Expr::StructLit { fields, .. } => fields.iter().any(|(_, e)| expr_uses_map(e)),
        Expr::ArrayLit { elements } => elements.iter().any(expr_uses_map),
        Expr::Variable { .. }
        | Expr::This
        | Expr::Number(_)
        | Expr::Int(_)
        | Expr::Bool(_)
        | Expr::Null
        | Expr::String(_) => false,
    }
}

fn program_uses_string_eq(
    program: &crate::ast::Program,
    classes: &HashMap<String, ClassDecl>,
) -> bool {
    for item in &program.items {
        if let crate::ast::TopLevel::Class(c) = item {
            if class_uses_string_eq(c) {
                return true;
            }
        }
    }
    for class in classes.values() {
        if class.name != ENTRY_CLASS && class_uses_string_eq(class) {
            return true;
        }
    }
    false
}

fn class_uses_string_eq(class: &ClassDecl) -> bool {
    for m in &class.methods {
        if block_uses_string_eq(&m.body) {
            return true;
        }
    }
    false
}

fn block_uses_string_eq(block: &crate::ast::Block) -> bool {
    for stmt in &block.stmts {
        if stmt_uses_string_eq(stmt) {
            return true;
        }
    }
    false
}

fn stmt_uses_string_eq(stmt: &crate::ast::Stmt) -> bool {
    match stmt {
        Stmt::Match { subject, arms } => {
            expr_uses_string_eq(subject) || arms.iter().any(|arm| block_uses_string_eq(&arm.body))
        }
        crate::ast::Stmt::Let { init, .. } => init.as_ref().is_some_and(expr_uses_string_eq),
        Stmt::SetField { value: e, .. } | Stmt::Throw(e) | Stmt::Return(e) | Stmt::Expr(e) => {
            expr_uses_string_eq(e)
        }
        crate::ast::Stmt::If {
            cond,
            then_branch,
            else_branch,
        } => {
            expr_uses_string_eq(cond)
                || block_uses_string_eq(then_branch)
                || else_branch
                    .as_ref()
                    .is_some_and(|b| block_uses_string_eq(b))
        }
        crate::ast::Stmt::For {
            init,
            cond,
            step,
            body,
        } => {
            init.as_ref()
                .is_some_and(|s| stmt_uses_string_eq(s.as_ref()))
                || cond.as_ref().is_some_and(expr_uses_string_eq)
                || step.as_ref().is_some_and(expr_uses_string_eq)
                || block_uses_string_eq(body)
        }
        Stmt::WithScope { body: b, .. } | Stmt::Block(b) => block_uses_string_eq(b),
    }
}

fn expr_uses_string_eq(expr: &crate::ast::Expr) -> bool {
    match expr {
        Expr::Arrow { .. } => false,
        Expr::Variant { args, .. } => args.iter().flatten().any(expr_uses_string_eq),
        crate::ast::Expr::Call { callee, args } => {
            callee == "naxus_string_eq" || args.iter().any(expr_uses_string_eq)
        }
        crate::ast::Expr::MethodCall { receiver, args, .. } => {
            expr_uses_string_eq(receiver) || args.iter().any(expr_uses_string_eq)
        }
        crate::ast::Expr::Binary { left, right, .. } => {
            expr_uses_string_eq(left) || expr_uses_string_eq(right)
        }
        crate::ast::Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => {
            expr_uses_string_eq(cond)
                || expr_uses_string_eq(then_expr)
                || expr_uses_string_eq(else_expr)
        }
        crate::ast::Expr::Field { object, .. } => expr_uses_string_eq(object),
        crate::ast::Expr::Index { object, index } => {
            expr_uses_string_eq(object) || expr_uses_string_eq(index)
        }
        crate::ast::Expr::IndexAssign {
            object,
            index,
            value,
        } => {
            expr_uses_string_eq(object) || expr_uses_string_eq(index) || expr_uses_string_eq(value)
        }
        crate::ast::Expr::Assign { value, .. } => expr_uses_string_eq(value),
        crate::ast::Expr::StructLit { fields, .. } => {
            fields.iter().any(|(_, e)| expr_uses_string_eq(e))
        }
        crate::ast::Expr::New {
            entries,
            struct_fields,
            ..
        } => {
            entries
                .iter()
                .any(|(a, b)| expr_uses_string_eq(a) || expr_uses_string_eq(b))
                || struct_fields.iter().any(|(_, e)| expr_uses_string_eq(e))
        }
        crate::ast::Expr::AnonStructLit { fields } => {
            fields.iter().any(|(_, e)| expr_uses_string_eq(e))
        }
        crate::ast::Expr::ArrayLit { elements } => elements.iter().any(expr_uses_string_eq),
        crate::ast::Expr::Variable { .. }
        | crate::ast::Expr::This
        | crate::ast::Expr::Number(_)
        | crate::ast::Expr::Int(_)
        | crate::ast::Expr::Bool(_)
        | crate::ast::Expr::Null
        | crate::ast::Expr::String(_) => false,
    }
}

fn inject_runtime_externs(extern_fns: &mut std::collections::HashMap<String, FunctionAst>) {
    let eq = FunctionAst {
        name: "naxus_string_eq".to_string(),
        params: vec![
            MethodParam {
                name: "a".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
            MethodParam {
                name: "b".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
        ],
        return_type_name: "double".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns.entry(eq.name.clone()).or_insert(eq);
    let route_match_int = FunctionAst {
        name: "naxus_http_route_param_match_int".to_string(),
        params: vec![
            MethodParam {
                name: "pattern".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
            MethodParam {
                name: "path".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
        ],
        return_type_name: "double".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns
        .entry(route_match_int.name.clone())
        .or_insert(route_match_int);
    let route_match = FunctionAst {
        name: "naxus_http_route_param_match".to_string(),
        params: vec![
            MethodParam {
                name: "pattern".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
            MethodParam {
                name: "path".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
        ],
        return_type_name: "double".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns
        .entry(route_match.name.clone())
        .or_insert(route_match);
    let route_int = FunctionAst {
        name: "naxus_http_route_param_int".to_string(),
        params: vec![
            MethodParam {
                name: "pattern".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
            MethodParam {
                name: "path".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
        ],
        return_type_name: "int".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns
        .entry(route_int.name.clone())
        .or_insert(route_int);
    let route_string = FunctionAst {
        name: "naxus_http_route_param_string".to_string(),
        params: vec![
            MethodParam {
                name: "pattern".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
            MethodParam {
                name: "path".to_string(),
                type_name: "string".to_string(),
                is_variadic: false,
            },
        ],
        return_type_name: "string".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns
        .entry(route_string.name.clone())
        .or_insert(route_string);
    let parse_query = FunctionAst {
        name: "naxus_http_parse_query".to_string(),
        params: vec![MethodParam {
            name: "query".to_string(),
            type_name: "string".to_string(),
            is_variadic: false,
        }],
        return_type_name: "native".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns
        .entry(parse_query.name.clone())
        .or_insert(parse_query);
    let http_get = FunctionAst {
        name: "naxus_http_get".to_string(),
        params: vec![MethodParam {
            name: "url".to_string(),
            type_name: "string".to_string(),
            is_variadic: false,
        }],
        return_type_name: "string".to_string(),
        body: None,
        is_extern: true,
        c_abi: false,
        borrowed_from: None,
        counted_by: None,
    };
    extern_fns.entry(http_get.name.clone()).or_insert(http_get);
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::load::load_program;
    use std::path::PathBuf;

    #[test]
    fn resolve_examples_layout() {
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../examples/main.nx");
        let prog = load_program(&root).expect("load");
        let di = resolve(&prog).expect("di");
        assert_eq!(di.entry_class, "App");
        assert_eq!(di.providers, vec!["GreetingService", "App"]);
    }
}
