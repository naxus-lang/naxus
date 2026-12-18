//! コンパイル時デコレータ基盤（組み込みは `@decorator()` のみ）。

pub(crate) mod class_rules;
mod compose;
pub use compose::CallComposition;
pub mod http;
mod registry;
mod scoped;
pub mod transactional;

use std::collections::{HashMap, HashSet};

use crate::ast::{ClassDecl, CtorParam, Decorator, Expr, Stmt};
use crate::diagnostic::Diagnostic;
use crate::sem::di::ResolvedDi;
pub use http::HttpRoute;
pub use registry::registered_handler_names;

pub const META_DECORATOR_NAME: &str = "decorator";

/// `@decorator()` 付きデコレータ定義 class か（load / sem 共有）。
pub fn is_decorator_definition_class(class: &ClassDecl) -> bool {
    class.decorators.iter().any(is_meta_decorator)
}

#[derive(Debug, Clone)]
pub struct DecoratorDefinition {
    pub class_name: String,
    pub ctor_params: Vec<CtorParam>,
    /// `describe()` が返す文字列定数。空ならこのデコレータにルートの意味はない。
    pub meta: HashMap<String, String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum DecoratorSite {
    Class {
        class_name: String,
    },
    Method {
        class_name: String,
        method_name: String,
    },
    Struct {
        struct_name: String,
    },
}

#[derive(Debug, Clone)]
pub struct DecoratorApplication {
    pub span: Option<crate::ast::SourceSpan>,
    pub site: DecoratorSite,
    pub decorator_name: String,
    pub args: Vec<Expr>,
}

#[derive(Debug, Clone, Default)]
pub struct DecoratorArtifacts {
    pub server: Option<String>,
    pub restrictions: HashMap<String, String>,
    pub regions: bool,
    pub allocation_errors: bool,
    pub provider_subscriptions: bool,
    pub region_factories: std::collections::BTreeSet<String>,
    pub pool_rows: std::collections::BTreeSet<String>,
    pub layouts: HashMap<String, crate::layout::Options>,
    /// Throw tags follow sorted struct names for deterministic IR.
    pub errors: std::collections::BTreeSet<String>,
    pub http_handlers: HashSet<String>,
    pub lifecycle: HashMap<String, (String, String)>,
    pub entries: HashMap<(String, String), Vec<CallComposition>>,
    /// Ordinary method boundaries return a value to their immediate caller.
    pub method_hooks: std::collections::BTreeMap<(String, String), Vec<CallComposition>>,
    pub compositions: HashMap<(String, String), CallComposition>,
    /// `@Scoped` を宣言した class → スコープを識別する class 名。未指定はアプリ共有。
    pub class_scopes: HashMap<String, String>,
    pub http_routes: HashMap<String, Vec<HttpRoute>>,
    /// トランザクションを宣言した (class, method)。
    pub transactional_methods: HashSet<(String, String)>,
    /// パッケージが宣言した開始・終了。名前は `.nx` の describe から来る。
    pub transaction: Option<transactional::TransactionSpec>,
}

pub(crate) fn process_decorators(
    definitions: &HashMap<String, DecoratorDefinition>,
    policies: &class_rules::Policies,
    classes: &HashMap<String, ClassDecl>,
    structs: &HashMap<String, crate::ast::StructDecl>,
) -> Result<(DecoratorArtifacts, Vec<Diagnostic>), String> {
    let mut warnings = Vec::new();
    let applications = collect_applications(classes, structs, definitions, &mut warnings)?;

    let mut artifacts = DecoratorArtifacts::default();
    registry::run_registered_handlers(
        &applications,
        classes,
        structs,
        definitions,
        &mut artifacts,
    )?;
    let used = compose::plan(classes, &applications, definitions, &mut artifacts)?;
    for app in &applications {
        let meta = &definitions[&app.decorator_name].meta;
        if let Some(effect) = meta.get("forbid") {
            let name = match &app.site {
                DecoratorSite::Class { class_name } | DecoratorSite::Method { class_name, .. } => {
                    class_name
                }
                _ => return Err("依存制約は class またはメソッドに指定してください".into()),
            };
            if classes[name].kind != crate::ast::DeclKind::Class
                || !matches!(effect.as_str(), "heap" | "runtime" | "os")
                || !app.args.is_empty()
            {
                return Err(format!("{}: 依存制約の指定が不正です", app.decorator_name));
            }
            artifacts
                .restrictions
                .insert(app.decorator_name.clone(), effect.clone());
        }
        if let Some(role) = meta.get("layout") {
            let DecoratorSite::Struct { struct_name } = &app.site else {
                return Err("配置指定は struct 専用です".into());
            };
            if structs[struct_name].is_enum() {
                return Err("enum への配置指定は未対応です".into());
            }
            let options = artifacts.layouts.entry(struct_name.clone()).or_default();
            match (role.as_str(), app.args.as_slice()) {
                ("representation", [Expr::String(s)]) if s == "C" && !options.c => options.c = true,
                ("alignment", [Expr::Int(n)])
                    if *n > 0
                        && (*n as u64).is_power_of_two()
                        && *n <= crate::layout::TARGET.max_align as i64
                        && options.align.is_none() =>
                {
                    options.align = Some(*n as u64)
                }
                _ => {
                    return Err(format!(
                        "{struct_name}: 配置指定が不正または重複しています。表現は C、境界は 1〜64 の 2 のべき乗です"
                    ));
                }
            }
        }
        if meta.get("interceptor").is_some_and(|s| s == "true")
            && !matches!(&app.site,DecoratorSite::Class{class_name} if classes[class_name].kind==crate::ast::DeclKind::Class)
        {
            return Err("@Interceptor() は DI class に指定してください".into());
        }
        if let Some(open) = meta.get("open") {
            let DecoratorSite::Class { class_name } = &app.site else {
                return Err("lifecycle は class にだけ指定できます".into());
            };
            let close = meta.get("close").ok_or("lifecycle の close が必要です")?;
            if artifacts.class_scopes.contains_key(class_name)
                || classes[class_name].kind != crate::ast::DeclKind::Class
            {
                return Err(format!(
                    "{class_name}: lifecycle はアプリ共有 class 専用です"
                ));
            }
            if artifacts
                .lifecycle
                .insert(class_name.clone(), (open.clone(), close.clone()))
                .is_some()
            {
                return Err(format!("{class_name}: lifecycle が重複しています"));
            }
        }
    }
    let registered = registry::registered_handler_names();
    for app in &applications {
        let described = definitions
            .get(&app.decorator_name)
            .is_some_and(|def| !def.meta.is_empty());
        let inspected = matches!(&app.site, DecoratorSite::Class{class_name} if policies.used.contains(&(class_name.clone(),app.decorator_name.clone())));
        if !inspected
            && !registered.contains(app.decorator_name.as_str())
            && !described
            && !used.contains(&(app.site.clone(), app.decorator_name.clone()))
        {
            let warning = Diagnostic::warning(format!(
                "デコレータ `{}` に compile-time handler が未登録のため、効果は適用されません",
                app.decorator_name
            ));
            warnings.push(match &app.site {
                DecoratorSite::Class { class_name } | DecoratorSite::Method { class_name, .. } => {
                    warning.located(&classes[class_name], app.span)
                }
                _ => warning,
            });
        }
    }

    Ok((artifacts, warnings))
}

pub(crate) fn collect_definitions(
    classes: &HashMap<String, ClassDecl>,
) -> Result<HashMap<String, DecoratorDefinition>, String> {
    let mut defs = HashMap::new();
    for class in classes.values() {
        if class.name == META_DECORATOR_NAME {
            return Err(format!(
                "class 名 `{META_DECORATOR_NAME}` は組み込みメタデコレータ用に予約されています"
            ));
        }
        if !is_decorator_definition_class(class) {
            continue;
        }
        validate_meta_decorator_class(class)
            .map_err(|e| class.locate(class.decorators.first().and_then(|d| d.span), e))?;
        compose::validate_definition(class).map_err(|e| {
            class.locate(
                class
                    .methods
                    .iter()
                    .find(|m| m.name == "compose")
                    .and_then(|m| m.span),
                e,
            )
        })?;
        if defs.contains_key(&class.name) {
            return Err(format!("内部エラー: デコレータ定義が重複: {}", class.name));
        }
        defs.insert(
            class.name.clone(),
            DecoratorDefinition {
                class_name: class.name.clone(),
                ctor_params: class.ctor_params.clone(),
                meta: decorator_meta(class)?,
            },
        );
    }
    Ok(defs)
}

fn is_meta_decorator(dec: &Decorator) -> bool {
    dec.name == META_DECORATOR_NAME
}

fn validate_meta_decorator_class(class: &ClassDecl) -> Result<(), String> {
    let metas: Vec<_> = class
        .decorators
        .iter()
        .filter(|d| is_meta_decorator(d))
        .collect();
    if metas.len() != 1 {
        return Err(format!(
            "class {}: デコレータ定義には `@decorator()` を 1 個だけ付けてください",
            class.name
        ));
    }
    let meta = metas[0];
    if !meta.paren {
        return Err(format!(
            "class {}: メタデコレータは `@decorator()` の形で書いてください（`()` 必須）",
            class.name
        ));
    }
    if !meta.args.is_empty() {
        return Err(format!(
            "class {}: `@decorator()` に引数は書けません",
            class.name
        ));
    }
    if class.methods.iter().any(|m| !m.decorators.is_empty()) {
        return Err(format!(
            "class {}: デコレータ定義 class のメソッドにデコレータは付けられません（MVP）",
            class.name
        ));
    }
    Ok(())
}

fn decorator_meta(class: &ClassDecl) -> Result<HashMap<String, String>, String> {
    let describes: Vec<_> = class
        .methods
        .iter()
        .filter(|m| m.name == "describe")
        .collect();
    if describes.is_empty() {
        return Ok(HashMap::new());
    }
    if describes.len() != 1 || !describes[0].params.is_empty() {
        return Err(format!(
            "class {}: describe() は引数なしで一度だけ定義してください",
            class.name
        ));
    }
    let [
        Stmt::Return(Expr::New {
            entries,
            struct_fields,
            type_args,
            field_map: None,
            ..
        }),
    ] = describes[0].body.stmts.as_slice()
    else {
        return Err(format!(
            "class {}: describe() は文字列フィールドの return new だけです",
            class.name
        ));
    };
    if !entries.is_empty() || !type_args.is_empty() {
        return Err(format!(
            "class {}: describe() の値は文字列フィールドだけです",
            class.name
        ));
    }
    let mut meta = HashMap::new();
    for (name, value) in struct_fields {
        let Expr::String(text) = value else {
            return Err(format!(
                "class {}: describe() の `{name}` は文字列定数です",
                class.name
            ));
        };
        meta.insert(name.clone(), text.clone());
    }
    Ok(meta)
}

pub(super) fn native_releases(
    program: &crate::ast::Program,
    definitions: &HashMap<String, DecoratorDefinition>,
    classes: &HashMap<String, ClassDecl>,
) -> Result<HashMap<String, String>, String> {
    let mut releases = HashMap::new();
    for (name, dec) in &program.resources {
        let def = resolve_application(dec, definitions)?;
        validate_arguments(dec, def, classes)?;
        let [Expr::String(release)] = dec.args.as_slice() else {
            return Err(format!("extern type {name} の解放関数がありません"));
        };
        if !def
            .meta
            .get("resource")
            .is_some_and(|role| role == "native")
        {
            return Err(format!(
                "extern type {name} に native 資源のデコレータが必要です"
            ));
        }
        releases.insert(name.clone(), release.clone());
    }
    Ok(releases)
}

fn collect_applications(
    classes: &HashMap<String, ClassDecl>,
    structs: &HashMap<String, crate::ast::StructDecl>,
    definitions: &HashMap<String, DecoratorDefinition>,
    _warnings: &mut Vec<Diagnostic>,
) -> Result<Vec<DecoratorApplication>, String> {
    let def_class_names: HashSet<_> = definitions.keys().cloned().collect();
    let mut out = Vec::new();

    for class in classes.values() {
        if def_class_names.contains(&class.name) {
            continue;
        }
        for dec in &class.decorators {
            if is_meta_decorator(dec) {
                return Err(format!(
                    "class {}: `@decorator()` はデコレータ定義 class にだけ付けられます",
                    class.name
                ));
            }
            let def =
                resolve_application(dec, definitions).map_err(|e| class.locate(dec.span, e))?;
            validate_application_args(dec, def, classes).map_err(|e| class.locate(dec.span, e))?;
            out.push(DecoratorApplication {
                span: dec.span,
                site: DecoratorSite::Class {
                    class_name: class.name.clone(),
                },
                decorator_name: dec.name.clone(),
                args: dec.args.clone(),
            });
        }
        for method in &class.methods {
            for dec in &method.decorators {
                if is_meta_decorator(dec) {
                    return Err(format!(
                        "class {}.{}(): `@decorator()` は class にだけ付けられます",
                        class.name, method.name
                    ));
                }
                let def =
                    resolve_application(dec, definitions).map_err(|e| class.locate(dec.span, e))?;
                validate_application_args(dec, def, classes)
                    .map_err(|e| class.locate(dec.span, e))?;
                out.push(DecoratorApplication {
                    span: dec.span,
                    site: DecoratorSite::Method {
                        class_name: class.name.clone(),
                        method_name: method.name.clone(),
                    },
                    decorator_name: dec.name.clone(),
                    args: dec.args.clone(),
                });
            }
        }
    }
    for st in structs.values() {
        for dec in &st.decorators {
            if is_meta_decorator(dec) {
                return Err(format!(
                    "struct {}: `@decorator()` は class にだけ付けられます",
                    st.name
                ));
            }
            let def = resolve_application(dec, definitions)?;
            validate_application_args(dec, def, classes)?;
            out.push(DecoratorApplication {
                span: dec.span,
                site: DecoratorSite::Struct {
                    struct_name: st.name.clone(),
                },
                decorator_name: dec.name.clone(),
                args: dec.args.clone(),
            });
        }
    }
    Ok(out)
}

fn resolve_application<'a>(
    dec: &Decorator,
    definitions: &'a HashMap<String, DecoratorDefinition>,
) -> Result<&'a DecoratorDefinition, String> {
    if !dec.paren {
        return Err(format!(
            "デコレータ `@{}` は `@{}(...)` の形で書いてください（`()` 必須）",
            dec.name, dec.name
        ));
    }
    definitions.get(&dec.name).ok_or_else(|| {
        format!(
            "デコレータ `@{}` の定義 class がありません（`@decorator()` 付き class `{}` を import してください）",
            dec.name, dec.name
        )
    })
}

fn validate_application_args(
    dec: &Decorator,
    def: &DecoratorDefinition,
    classes: &HashMap<String, ClassDecl>,
) -> Result<(), String> {
    if def.meta.contains_key("resource") {
        return Err("資源のデコレータは extern type にだけ指定できます".into());
    }
    validate_arguments(dec, def, classes)
}

fn validate_arguments(
    dec: &Decorator,
    def: &DecoratorDefinition,
    classes: &HashMap<String, ClassDecl>,
) -> Result<(), String> {
    if def.meta.get("prefix").is_some_and(|s| !s.is_empty()) {
        return http::validate_prefix_args(dec);
    }
    if def.meta.get("compose").is_some_and(|s| s == "ctor") {
        return http::validate_compose_args(dec);
    }
    if def.meta.get("owner").is_some_and(|s| !s.is_empty()) {
        return transactional::validate_transactional_args(dec.args.len());
    }
    if dec.args.len() != def.ctor_params.len() {
        return Err(format!(
            "デコレータ `@{}` の引数は {} 個です（いま: {}）",
            def.class_name,
            def.ctor_params.len(),
            dec.args.len()
        ));
    }
    for (arg, param) in dec.args.iter().zip(&def.ctor_params) {
        if param.type_name == "MethodRef" {
            compose::validate_method_arg(arg, classes)
                .map_err(|e| format!("@{} の `{}`: {e}", dec.name, param.name))?;
        } else if param.type_name == "ClassRef" {
            let Expr::Variable { name, .. } = arg else {
                return Err(format!(
                    "@{} の `{}` には class 名を指定してください",
                    dec.name, param.name
                ));
            };
            if !classes
                .get(name)
                .is_some_and(|c| c.kind == crate::ast::DeclKind::Class)
            {
                return Err(format!(
                    "@{}: class `{name}` を解決できません（import を確認してください）",
                    dec.name
                ));
            }
        } else {
            validate_const_arg(arg, &param.type_name)?;
        }
    }
    Ok(())
}

pub(crate) fn validate_const_arg(arg: &Expr, type_name: &str) -> Result<(), String> {
    match type_name {
        "string" => {
            if !matches!(arg, Expr::String(_)) {
                return Err("デコレータ引数は string リテラルである必要があります".to_string());
            }
        }
        "double" => {
            if !matches!(arg, Expr::Number(_)) {
                return Err("デコレータ引数は double リテラルである必要があります".to_string());
            }
        }
        "int" => {
            if !matches!(arg, Expr::Int(_)) {
                return Err("デコレータ引数は int リテラルである必要があります".to_string());
            }
        }
        "boolean" => {
            if !matches!(arg, Expr::Bool(_)) {
                return Err(
                    "デコレータ引数は true / false リテラルである必要があります".to_string()
                );
            }
        }
        other => return Err(format!("デコレータ定義の未対応 ctor 型です: {other}")),
    }
    Ok(())
}

pub(crate) fn string_from_arg(expr: &Expr) -> Result<String, String> {
    match expr {
        Expr::String(s) => Ok(s.clone()),
        _ => Err("デコレータ引数は文字列リテラルである必要があります".to_string()),
    }
}

pub fn validate_http_after_resolve(
    di: &ResolvedDi,
    artifacts: &DecoratorArtifacts,
) -> Result<(), String> {
    http::validate_routes(di, &artifacts.http_routes)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reserved_meta_class_name() {
        use std::collections::HashMap;
        let mut classes = HashMap::new();
        classes.insert(
            META_DECORATOR_NAME.to_string(),
            ClassDecl {
                source: None,
                kind: crate::ast::DeclKind::Class,
                name: META_DECORATOR_NAME.to_string(),
                type_params: vec![],
                decorators: vec![Decorator {
                    span: None,
                    name: META_DECORATOR_NAME.to_string(),
                    args: vec![],
                    paren: true,
                }],
                instance_fields: vec![],
                ctor_params: vec![],
                methods: vec![],
            },
        );
        let err = collect_definitions(&classes).expect_err("reserved");
        assert!(err.contains("予約"));
    }

    #[test]
    fn meta_requires_paren() {
        let mut c = ClassDecl {
            source: None,
            kind: crate::ast::DeclKind::Class,
            name: "Get".to_string(),
            type_params: vec![],
            decorators: vec![Decorator {
                span: None,
                name: "decorator".to_string(),
                args: vec![],
                paren: false,
            }],
            instance_fields: vec![],
            ctor_params: vec![],
            methods: vec![],
        };
        let m = validate_meta_decorator_class(&c);
        assert!(m.is_err());
        c.decorators[0].paren = true;
        assert!(validate_meta_decorator_class(&c).is_ok());
    }
}
