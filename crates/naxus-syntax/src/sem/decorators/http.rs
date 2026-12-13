//! HTTP 用 compile-time decorator handler（stdlib の `Get` / `Controller`）。

use std::collections::HashMap;

use crate::ast::{Block, ClassDecl, Decorator, Expr, MethodDecl, MethodParam, Stmt, StructDecl};
use crate::sem::decorators::{
    DecoratorApplication, DecoratorArtifacts, DecoratorDefinition, DecoratorSite, string_from_arg,
    validate_const_arg,
};
use crate::sem::di::ResolvedDi;
use crate::sem::types::{
    HTTP_HANDLE_METHOD, HTTP_REQUEST_STRUCT, HTTP_RESPONSE_STRUCT, ValType, is_primitive_type,
    method_return_type,
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PathParamKind {
    Int,
    String,
}

#[derive(Debug, Clone)]
pub struct HttpRoute {
    pub http_method: String,
    pub path: String,
    pub handler_method: String,
    /// `@HttpCompose` 時に `this.<field>.method()` へ委譲するフィールド名。
    pub delegate_field: Option<String>,
    /// パス末尾の `/:name` と仮引数型（`int` / `string`）。
    pub path_param: Option<(String, PathParamKind)>,
    /// 合成 `handle` が `req` をハンドラに渡す（`POST` / `GET(req: HttpRequest)`）。
    pub handler_passes_req: bool,
}

pub fn validate_prefix_args(dec: &Decorator) -> Result<(), String> {
    match dec.args.len() {
        0 => Ok(()),
        1 => validate_const_arg(&dec.args[0], "string"),
        n => Err(format!(
            "デコレータ `@{}` の引数は 0 個または 1 個です（いま: {n}）",
            dec.name
        )),
    }
}

pub fn accumulate_http(
    applications: &[DecoratorApplication],
    classes: &HashMap<String, ClassDecl>,
    _structs: &HashMap<String, StructDecl>,
    definitions: &HashMap<String, DecoratorDefinition>,
    artifacts: &mut DecoratorArtifacts,
) -> Result<(), String> {
    let mut prefixes: HashMap<String, String> = HashMap::new();
    let mut routes_by_class: HashMap<String, Vec<HttpRoute>> = HashMap::new();

    for app in applications {
        let Some(meta) = definitions.get(&app.decorator_name) else {
            continue;
        };
        if meta.meta.get("prefix").is_some_and(|s| !s.is_empty()) {
            let DecoratorSite::Class { class_name } = &app.site else {
                return Err(format!(
                    "デコレータ `@{}` は class にだけ付けられます（いま: {class_name} のメソッド）",
                    app.decorator_name,
                    class_name = match &app.site {
                        DecoratorSite::Method { class_name, .. } => class_name,
                        _ => unreachable!(),
                    }
                ));
            };
            let prefix = controller_prefix_args(&app.args)?;
            prefixes.insert(class_name.clone(), prefix);
        }
    }

    for app in applications {
        let Some(meta) = definitions.get(&app.decorator_name) else {
            continue;
        };
        let Some(http_method) = meta.meta.get("method").filter(|s| !s.is_empty()) else {
            continue;
        };
        let http_method = http_method.clone();
        let is_post = http_method == "POST";
        let DecoratorSite::Method {
            class_name,
            method_name,
        } = &app.site
        else {
            return Err(format!(
                "デコレータ `@Get` はメソッドにだけ付けられます（いま: class {class_name}）",
                class_name = match &app.site {
                    DecoratorSite::Class { class_name } => class_name,
                    _ => unreachable!(),
                }
            ));
        };
        let class = classes
            .get(class_name)
            .ok_or_else(|| format!("内部エラー: class がありません: {class_name}"))?;
        if class.methods.iter().any(|m| m.name == HTTP_HANDLE_METHOD) {
            return Err(format!(
                "class {class_name}: 手書きの `handle()` と `@{}` は同時に使えません",
                app.decorator_name
            ));
        }
        let method = class
            .methods
            .iter()
            .find(|m| m.name == *method_name)
            .ok_or_else(|| {
                format!("内部エラー: method がありません: {class_name}.{method_name}")
            })?;
        if is_post {
            if method.params.len() != 1 {
                return Err(format!(
                    "class {class_name}.{method_name}(): `@{}` は `req: {HTTP_REQUEST_STRUCT}` の仮引数 1 個が必要です",
                    app.decorator_name
                ));
            }
            if method.params[0].type_name != HTTP_REQUEST_STRUCT {
                return Err(format!(
                    "class {class_name}.{method_name}(): `@{}` の仮引数は `{HTTP_REQUEST_STRUCT}` 型です",
                    app.decorator_name
                ));
            }
        }
        let path_index = meta
            .ctor_params
            .iter()
            .position(|p| meta.meta.get("path").is_some_and(|name| name == &p.name))
            .unwrap_or(0);
        let path = string_from_arg(app.args.get(path_index).ok_or_else(|| {
            format!(
                "デコレータ `@{}` のパス引数がありません",
                app.decorator_name
            )
        })?)?;
        let prefix = prefixes.get(class_name).map(|s| s.as_str()).unwrap_or("");
        let full_path = join_controller_path(prefix, &path);
        let path_param = parse_path_param(&full_path)?;
        if is_post {
            if !method.params.is_empty() && path_param.is_none() {
                // already validated POST req above
            } else if path_param.is_some() {
                return Err(format!(
                    "class {class_name}.{method_name}(): `@Post` にパスパラメータ `/:name` は未対応です"
                ));
            }
        } else if let Some(ref pname) = path_param {
            if method.params.len() != 1 {
                return Err(format!(
                    "class {class_name}.{method_name}(): `@Get(\"…/:{pname}\")` は仮引数 1 個が必要です"
                ));
            }
            if method.params[0].name != *pname {
                return Err(format!(
                    "class {class_name}.{method_name}(): パスパラメータ `:{pname}` と同名の仮引数が必要です"
                ));
            }
            if method.params[0].type_name != "int" && method.params[0].type_name != "string" {
                return Err(format!(
                    "class {class_name}.{method_name}(): パスパラメータ `:{pname}` の仮引数は `int` または `string` です（いま: `{}`）",
                    method.params[0].type_name
                ));
            }
        } else if method.params.len() == 1 {
            if method.params[0].type_name != HTTP_REQUEST_STRUCT {
                return Err(format!(
                    "class {class_name}.{method_name}(): `@Get` の仮引数は `{HTTP_REQUEST_STRUCT}` のみです"
                ));
            }
        } else if !method.params.is_empty() {
            return Err(format!(
                "class {class_name}.{method_name}(): `@Get` 付きメソッドは仮引数なし、または `{HTTP_REQUEST_STRUCT}` 1 個です"
            ));
        }
        let path_param = path_param.map(|pname| {
            let kind = if method.params[0].type_name == "int" {
                PathParamKind::Int
            } else {
                PathParamKind::String
            };
            (pname, kind)
        });
        let handler_passes_req = is_post
            || (!is_post
                && path_param.is_none()
                && method.params.len() == 1
                && method.params[0].type_name == HTTP_REQUEST_STRUCT);
        let route = HttpRoute {
            http_method,
            path: full_path,
            handler_method: method_name.clone(),
            delegate_field: None,
            path_param,
            handler_passes_req,
        };
        routes_by_class
            .entry(class_name.clone())
            .or_default()
            .push(route);
    }

    artifacts.http_routes = routes_by_class;
    accumulate_http_compose(applications, classes, definitions, artifacts)?;
    Ok(())
}

pub fn validate_compose_args(dec: &Decorator) -> Result<(), String> {
    if dec.args.is_empty() {
        Ok(())
    } else {
        Err(format!(
            "デコレータ `@{}` に引数は書けません（いま: {} 個）",
            dec.name,
            dec.args.len()
        ))
    }
}

fn accumulate_http_compose(
    applications: &[DecoratorApplication],
    classes: &HashMap<String, ClassDecl>,
    definitions: &HashMap<String, DecoratorDefinition>,
    artifacts: &mut DecoratorArtifacts,
) -> Result<(), String> {
    let snapshot = artifacts.http_routes.clone();
    for app in applications {
        if !definitions
            .get(&app.decorator_name)
            .is_some_and(|def| def.meta.get("compose").is_some_and(|kind| kind == "ctor"))
        {
            continue;
        }
        let DecoratorSite::Class { class_name } = &app.site else {
            return Err(format!(
                "デコレータ `@HttpCompose` は class にだけ付けられます（いま: メソッド）"
            ));
        };
        let class = classes
            .get(class_name)
            .ok_or_else(|| format!("内部エラー: class がありません: {class_name}"))?;
        if class.methods.iter().any(|m| m.name == HTTP_HANDLE_METHOD) {
            return Err(format!(
                "class {class_name}: 手書き `handle()` と `@HttpCompose` は同時に使えません"
            ));
        }
        for m in &class.methods {
            if !m.decorators.is_empty() {
                return Err(format!(
                    "class {class_name}.{}(): `@HttpCompose` class のメソッドに HTTP デコレータは付けられません",
                    m.name
                ));
            }
        }
        let mut merged = Vec::new();
        for p in &class.ctor_params {
            if is_primitive_type(p.type_name.as_str()) {
                return Err(format!(
                    "class {class_name}: `@HttpCompose` の ctor は controller class のみ受け取れます（いま: `{}`）",
                    p.type_name
                ));
            }
            let sub = snapshot.get(&p.type_name).ok_or_else(|| {
                format!(
                    "class {class_name}: ctor `{name}` の型 `{ty}` に HTTP ルートがありません",
                    name = p.name,
                    ty = p.type_name
                )
            })?;
            if sub.is_empty() {
                return Err(format!(
                    "class {class_name}: ctor `{name}` の型 `{ty}` のルート表が空です",
                    name = p.name,
                    ty = p.type_name
                ));
            }
            for r in sub {
                merged.push(HttpRoute {
                    delegate_field: Some(p.name.clone()),
                    ..r.clone()
                });
            }
        }
        if merged.is_empty() {
            return Err(format!(
                "class {class_name}: `@HttpCompose` の ctor に controller が 1 個以上必要です"
            ));
        }
        artifacts.http_routes.insert(class_name.clone(), merged);
    }
    Ok(())
}

pub fn validate_routes(
    di: &ResolvedDi,
    http_routes: &HashMap<String, Vec<HttpRoute>>,
) -> Result<(), String> {
    if !http_routes.is_empty()
        && (!di.structs.contains_key(HTTP_REQUEST_STRUCT)
            || !di.structs.contains_key(HTTP_RESPONSE_STRUCT))
    {
        return Err(
            "HTTP デコレータを使うには struct `HttpRequest` と `HttpResponse` を import してください"
                .to_string(),
        );
    }
    for (class_name, routes) in http_routes {
        let class = di
            .classes
            .get(class_name)
            .ok_or_else(|| format!("内部エラー: クラスがありません: {class_name}"))?;
        for route in routes {
            let owner =
                if let Some(field) = &route.delegate_field {
                    let param = class.ctor_params.iter().find(|p| p.name == *field).ok_or_else(|| {
                    format!(
                        "内部エラー: class {class_name} に委譲フィールド `{field}` がありません"
                    )
                })?;
                    param.type_name.as_str()
                } else {
                    class_name.as_str()
                };
            let owner_class = di
                .classes
                .get(owner)
                .ok_or_else(|| format!("内部エラー: クラスがありません: {owner}"))?;
            if !owner_class
                .methods
                .iter()
                .any(|m| m.name == route.handler_method)
            {
                return Err(format!(
                    "内部エラー: ルート先メソッドがありません: {owner}.{}",
                    route.handler_method
                ));
            }
            let ret =
                method_return_type(di, owner, &route.handler_method).map_err(|d| d.to_string())?;
            if ret != ValType::Struct(HTTP_RESPONSE_STRUCT.to_string()) {
                return Err(format!(
                    "class {class_name}.{}(): `@Get` の戻りは `{HTTP_RESPONSE_STRUCT}` である必要があります",
                    route.handler_method
                ));
            }
        }
    }
    Ok(())
}

pub fn synthetic_http_handle_method(routes: &[HttpRoute]) -> MethodDecl {
    let mut stmts = Vec::new();
    for route in routes {
        let handler_args = if route.handler_passes_req {
            vec![Expr::Variable {
                name: "req".to_string(),
                span: None,
            }]
        } else if let Some((_, kind)) = route.path_param {
            vec![route_param_expr(route, kind)]
        } else {
            vec![]
        };
        let receiver = if let Some(field) = &route.delegate_field {
            Expr::Field {
                object: Box::new(Expr::This),
                field: field.clone(),
            }
        } else {
            Expr::This
        };
        stmts.push(Stmt::If {
            cond: route_match_expr(route),
            then_branch: Block {
                spans: vec![],
                stmts: vec![Stmt::Return(Expr::MethodCall {
                    receiver: Box::new(receiver),
                    method: route.handler_method.clone(),
                    type_args: vec![],
                    args: handler_args,
                    span: None,
                })],
            },
            else_branch: None,
        });
    }
    stmts.push(Stmt::Return(Expr::New {
        type_name: HTTP_RESPONSE_STRUCT.to_string(),
        type_args: vec![],
        entries: vec![],
        struct_fields: vec![
            ("status".to_string(), Expr::Number(404.0)),
            ("body".to_string(), Expr::String("Not Found".to_string())),
            ("contentType".to_string(), Expr::String(String::new())),
        ],
        field_map: None,
        span: None,
    }));

    MethodDecl {
        span: None,
        name: HTTP_HANDLE_METHOD.to_string(),
        type_params: vec![],
        decorators: vec![],
        params: vec![MethodParam {
            name: "req".to_string(),
            type_name: HTTP_REQUEST_STRUCT.to_string(),
            is_variadic: false,
        }],
        return_type_name: None,
        body: Block {
            stmts,
            spans: vec![],
        },
    }
}

fn route_match_expr(route: &HttpRoute) -> Expr {
    let req_field = |field: &str| Expr::Field {
        object: Box::new(Expr::Variable {
            name: "req".to_string(),
            span: None,
        }),
        field: field.to_string(),
    };
    let str_eq = |field: &str, lit: &str| Expr::Call {
        callee: "naxus_string_eq".to_string(),
        args: vec![req_field(field), Expr::String(lit.to_string())],
    };
    let path_cond = match route.path_param {
        Some((_, PathParamKind::Int)) => Expr::Call {
            callee: "naxus_http_route_param_match_int".to_string(),
            args: vec![Expr::String(route.path.clone()), req_field("path")],
        },
        Some((_, PathParamKind::String)) => Expr::Call {
            callee: "naxus_http_route_param_match".to_string(),
            args: vec![Expr::String(route.path.clone()), req_field("path")],
        },
        None => str_eq("path", &route.path),
    };
    Expr::Binary {
        op: "*".to_string(),
        left: Box::new(str_eq("method", &route.http_method)),
        right: Box::new(path_cond),
    }
}

fn route_param_expr(route: &HttpRoute, kind: PathParamKind) -> Expr {
    let path_arg = Expr::Field {
        object: Box::new(Expr::Variable {
            name: "req".to_string(),
            span: None,
        }),
        field: "path".to_string(),
    };
    let callee = match kind {
        PathParamKind::Int => "naxus_http_route_param_int",
        PathParamKind::String => "naxus_http_route_param_string",
    };
    Expr::Call {
        callee: callee.to_string(),
        args: vec![Expr::String(route.path.clone()), path_arg],
    }
}

fn parse_path_param(path: &str) -> Result<Option<String>, String> {
    let Some(idx) = path.rfind("/:") else {
        return Ok(None);
    };
    if path[..idx].contains("/:") {
        return Err(format!(
            "HTTP パス `{path}` は `/:name` を 1 個だけ末尾に書けます"
        ));
    }
    let name = path[idx + 2..].trim();
    if name.is_empty() || name.contains('/') {
        return Err(format!("HTTP パスの `:param` 名が不正です: `{path}`"));
    }
    Ok(Some(name.to_string()))
}

fn controller_prefix_args(args: &[Expr]) -> Result<String, String> {
    match args.len() {
        0 => Ok(String::new()),
        1 => string_from_arg(&args[0]),
        n => Err(format!(
            "デコレータ `@Controller` の引数は 0 個または 1 個です（いま: {n}）"
        )),
    }
}

fn join_controller_path(prefix: &str, path: &str) -> String {
    let mut p = prefix.trim().to_string();
    if !p.is_empty() && !p.starts_with('/') {
        p = format!("/{p}");
    }
    let mut r = path.trim().to_string();
    if r.is_empty() {
        return p;
    }
    if !r.starts_with('/') {
        r = format!("/{r}");
    }
    if p.is_empty() {
        r
    } else {
        format!("{}{}", p.trim_end_matches('/'), r)
    }
}
