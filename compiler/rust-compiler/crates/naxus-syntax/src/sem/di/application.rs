//! Compile-time composition. The library describes roots, groups, configuration
//! bindings and listeners. No user function executes at compile time.
use super::*;
use crate::ast::{CtorParam, Decorator};
use crate::sem::decorators::DecoratorDefinition;
type Definitions = HashMap<String, DecoratorDefinition>;
#[derive(Default)]
struct Config {
    components: Vec<String>,
    settings: BTreeMap<String, String>,
    seen: HashSet<String>,
    active: HashSet<String>,
}
fn role<'a>(defs: &'a Definitions, d: &Decorator, k: &str) -> Option<&'a str> {
    defs.get(&d.name)?.meta.get(k).map(String::as_str)
}
impl Config {
    fn expand(
        &mut self,
        owner: &str,
        modules: &HashMap<String, Expr>,
        classes: &HashMap<String, ClassDecl>,
        defs: &Definitions,
        imports: &HashMap<String, Vec<String>>,
    ) -> Result<(), String> {
        if self.active.contains(owner) {
            return Err(format!("Module の循環参照: {owner}"));
        }
        if !self.seen.insert(owner.to_owned()) {
            return Ok(());
        }
        let Some(config) = modules.get(owner) else {
            self.components.push(owner.into());
            return Ok(());
        };
        self.active.insert(owner.into());
        let Expr::AnonStructLit { fields } = config else {
            return Err(format!("{owner}: 構成にはオブジェクトが必要です"));
        };
        let mut keys = HashSet::new();
        for (key, items) in fields {
            if !keys.insert(key) || !matches!(key.as_str(), "imports" | "providers") {
                return Err(format!(
                    "{owner}: 設定項目 {key} が不正または重複しています"
                ));
            }
            let Expr::ArrayLit { elements } = items else {
                return Err(format!("{key} は配列です"));
            };
            for e in elements {
                let (factory, arg) = if key == "providers" {
                    let Expr::Call { callee, args } = e else {
                        return Err("providers は provideX(Config) の配列です".into());
                    };
                    let [arg] = args.as_slice() else {
                        return Err(format!("{callee} には設定クラスを1つ指定してください"));
                    };
                    (Some(callee), arg)
                } else {
                    (None, e)
                };
                let Expr::Variable { name, .. } = arg else {
                    return Err(format!("{key}: class 名を指定してください"));
                };
                if name == "App"
                    || !classes.contains_key(name)
                    || !imports.get(owner).is_some_and(|xs| xs.contains(name))
                {
                    return Err(format!(
                        "{owner}: {name} は直接 import した class を指定してください"
                    ));
                }
                if let Some(factory) = factory {
                    if !defs
                        .values()
                        .any(|d| d.meta.get("factory") == Some(factory))
                    {
                        return Err(format!("未定義の構成関数です: {factory}"));
                    }
                    if self
                        .settings
                        .insert(factory.clone(), name.clone())
                        .is_some()
                    {
                        return Err(format!("設定が重複しています: {factory}"));
                    }
                } else {
                    self.expand(name, modules, classes, defs, imports)?;
                }
            }
        }
        self.active.remove(owner);
        Ok(())
    }
}
fn field(name: &str) -> Expr {
    Expr::Field {
        object: Box::new(Expr::This),
        field: name.into(),
    }
}
fn call(receiver: Expr, method: &str, args: Vec<Expr>) -> Expr {
    Expr::MethodCall {
        receiver: Box::new(receiver),
        method: method.into(),
        args,
        type_args: vec![],
        span: None,
    }
}
fn inject(c: &mut ClassDecl, ty: &str) -> Expr {
    if let Some(p) = c.ctor_params.iter().find(|p| p.type_name == ty) {
        return field(&p.name);
    }
    let name = format!("__nxComponent{}", c.ctor_params.len());
    c.ctor_params.push(CtorParam {
        name: name.clone(),
        type_name: ty.into(),
        span: None,
    });
    field(&name)
}
pub(super) fn expand(
    classes: &mut HashMap<String, ClassDecl>,
    defs: &Definitions,
    program: &Program,
) -> Result<Option<String>, String> {
    if !defs.values().any(|d| d.meta.contains_key("configuration")) {
        return Ok(None);
    }
    let mut modules = HashMap::new();
    for c in classes.values_mut() {
        for d in &mut c.decorators {
            let Some(mode) = role(defs, d, "configuration") else {
                continue;
            };
            if (mode == "root") != (c.name == "App")
                || d.args.len() != 1
                || modules.contains_key(&c.name)
            {
                return Err(format!("{} の構成指定が不正です", c.name));
            }
            modules.insert(c.name.clone(), d.args.remove(0));
        }
    }
    if !modules.contains_key("App") {
        return Err("App にアプリケーション構成を指定してください".into());
    }
    let mut config = Config::default();
    config.expand("App", &modules, classes, defs, &program.direct_imports)?;
    let mut setup = Vec::new();
    for (factory, ty) in config.settings {
        let mut matches = defs
            .values()
            .filter(|d| d.meta.get("factory") == Some(&factory));
        let meta = &matches.next().unwrap().meta;
        if matches.next().is_some() {
            return Err(format!("{factory} の定義が重複しています"));
        }
        if let Some(slot) = meta.get("binding") {
            for c in classes.values_mut() {
                for p in &mut c.ctor_params {
                    if p.type_name == *slot {
                        p.type_name = ty.clone();
                    }
                }
            }
        } else if let Some(method) = meta.get("setup") {
            let cfg = inject(classes.get_mut("App").unwrap(), &ty);
            setup.push(Stmt::Expr(call(cfg, method, vec![])));
        } else {
            return Err(format!("{factory} には binding または setup が必要です"));
        }
    }
    let mut listener = None;
    for p in &classes["App"].ctor_params {
        if let Some(m) = classes
            .get(&p.type_name)
            .and_then(|c| c.decorators.iter().find_map(|d| role(defs, d, "listen")))
        {
            if listener.is_some() {
                return Err("HTTP の入口は1つに限定されます".into());
            }
            listener = Some((p.clone(), m.to_string()));
        }
    }
    let run = classes
        .get_mut("App")
        .unwrap()
        .methods
        .iter_mut()
        .find(|m| m.name == "run")
        .ok_or("App.run が必要です")?;
    run.body
        .spans
        .splice(0..0, vec![Default::default(); setup.len()]);
    run.body.stmts.splice(0..0, setup);
    let Some((server, listen)) = listener else {
        if config.components.is_empty() {
            return Ok(None);
        }
        return Err("Controller を使用するには HTTP サーバーを App に注入してください".into());
    };
    let mut found = false;
    for stmt in &mut run.body.stmts {
        let (Stmt::Expr(e) | Stmt::Return(e)) = stmt else {
            continue;
        };
        if let Expr::MethodCall {
            receiver,
            method,
            args,
            ..
        } = e
            && matches!(&**receiver,Expr::Field{object,field} if matches!(&**object,Expr::This)&&field==&server.name)
            && method == &listen
        {
            let [port] = args.as_slice() else {
                return Err("listen にはポートを指定してください".into());
            };
            if found {
                return Err("listen の指定が重複しています".into());
            }
            found = true;
            let port = match port {
                Expr::Int(i) => Expr::Number(*i as f64),
                v => v.clone(),
            };
            *e = call(
                Expr::Variable {
                    name: "Http".into(),
                    span: None,
                },
                "serve",
                vec![port, field(&server.name)],
            );
        }
    }
    if !found {
        return Err("App.run 直下に listen が必要です".into());
    }
    let gateway = classes.get_mut(&server.type_name).unwrap();
    for ty in config.components {
        inject(gateway, &ty);
    }
    for c in classes.values_mut() {
        for m in &mut c.methods {
            if m.decorators
                .iter()
                .any(|d| role(defs, d, "method").is_some_and(|s| !s.is_empty()))
            {
                let kind = m.decorators.iter().find_map(|d| role(defs, d, "stream"));
                for d in &c.decorators {
                    if d.name == "Scoped"
                        && let [Expr::Variable { name, .. }] = d.args.as_slice()
                        && ((kind.is_some() && name == "HttpRequestScope")
                            || (kind.is_none() && name == "HttpConnectionScope"))
                    {
                        return Err(format!(
                            "{}.{}: HTTP ルートと配信のスコープが一致しません",
                            c.name, m.name
                        ));
                    }
                }
                if let Some(kind) = kind {
                    if c.decorators.iter().any(|d| d.name == "Transactional") {
                        return Err("配信には Transactional を指定できません".into());
                    }
                    stream(m, kind)?;
                }
                if m.is_async && m.return_type_name.is_none() {
                    m.return_type_name = Some("Future<HttpResponse>".into())
                }
                responses(&mut m.body)?;
            }
        }
    }
    Ok(Some(server.type_name))
}
fn responses(b: &mut Block) -> Result<(), String> {
    for s in &mut b.stmts {
        match s {
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                responses(then_branch)?;
                if let Some(b) = else_branch {
                    responses(b)?
                }
            }
            Stmt::Block(b) | Stmt::For { body: b, .. } => responses(b)?,
            Stmt::Return(e) => {
                if let Expr::MethodCall {
                    receiver,
                    method,
                    args,
                    ..
                } = e
                    && matches!(&**receiver,Expr::Variable{name,..} if name=="Http")
                    && matches!(
                        method.as_str(),
                        "ok" | "json" | "created" | "badRequest" | "notFound" | "noContent"
                    )
                {
                    let (status, json) = match method.as_str() {
                        "created" => (201., true),
                        "json" => (200., true),
                        "badRequest" => (400., false),
                        "notFound" => (404., false),
                        "noContent" => (204., false),
                        _ => (200., false),
                    };
                    let body = match args.as_slice() {
                        [x] if json => call(
                            Expr::Variable {
                                name: "Json".into(),
                                span: None,
                            },
                            "encode",
                            vec![x.clone()],
                        ),
                        [x] if status != 204. => x.clone(),
                        [] if matches!(status, 204. | 404.) => Expr::String(String::new()),
                        _ => return Err(format!("Http.{method} の引数が不正です")),
                    };
                    *e = response(status, body, json);
                }
            }
            _ => {}
        }
    }
    Ok(())
}
fn response(status: f64, body: Expr, json: bool) -> Expr {
    Expr::New {
        region: None,
        type_name: "HttpResponse".into(),
        type_args: vec![],
        entries: vec![],
        field_map: None,
        span: None,
        struct_fields: vec![
            ("status".into(), Expr::Number(status)),
            ("body".into(), body),
            (
                "contentType".into(),
                Expr::String(
                    if json {
                        "application/json"
                    } else {
                        "text/plain"
                    }
                    .into(),
                ),
            ),
        ],
    }
}

fn invoke(callee: &str, args: Vec<Expr>) -> Expr {
    Expr::Call {
        callee: callee.into(),
        args,
    }
}
fn checked(e: Expr) -> Stmt {
    Stmt::If {
        cond: Expr::Binary {
            op: "!=".into(),
            left: Box::new(e),
            right: Box::new(Expr::Int(0)),
        },
        then_branch: Block {
            spans: vec![],
            stmts: vec![Stmt::Return(response(
                400.,
                Expr::String(String::new()),
                false,
            ))],
        },
        else_branch: None,
    }
}
// A stream is driven by its connection. Each send suspends on backpressure,
// so a generator never borrows a yield value after its frame unwinds.
fn stream_body(b: &mut Block, socket: Option<&str>) -> Result<(), String> {
    for stmt in &mut b.stmts {
        match stmt {
            Stmt::For {
                init, cond, body, ..
            } => {
                if let Some(socket) = socket
                    && let Some(Stmt::Let {
                        name,
                        init: Some(Expr::Call { callee, args }),
                        ..
                    }) = init.as_deref()
                    && callee == "#stream"
                    && let [
                        Expr::MethodCall {
                            receiver,
                            method,
                            args,
                            type_args,
                            ..
                        },
                    ] = args.as_slice()
                    && matches!(&**receiver,Expr::Variable{name,..} if name==socket)
                    && matches!(method.as_str(), "messages" | "binaryMessages")
                    && args.is_empty()
                    && type_args.is_empty()
                {
                    let binary = method == "binaryMessages";
                    let item = if binary {
                        Expr::New {
                            region: None,
                            type_name: "WebSocketBinary".into(),
                            type_args: vec![],
                            entries: vec![],
                            field_map: None,
                            span: None,
                            struct_fields: vec![("bytes".into(), invoke("nx_ws_bytes", vec![]))],
                        }
                    } else {
                        invoke("nx_ws_text", vec![])
                    };
                    body.stmts.insert(
                        0,
                        Stmt::Let {
                            name: name.clone(),
                            init: Some(item),
                            type_ann: None,
                        },
                    );
                    body.spans.insert(0, Default::default());
                    *init = None;
                    *cond = Some(Expr::Binary {
                        op: "==".into(),
                        left: Box::new(invoke(
                            if binary {
                                "nx_ws_next_binary"
                            } else {
                                "nx_ws_next"
                            },
                            vec![],
                        )),
                        right: Box::new(Expr::Int(1)),
                    });
                }
                stream_body(body, socket)?;
            }
            Stmt::If {
                then_branch,
                else_branch,
                ..
            } => {
                stream_body(then_branch, socket)?;
                if let Some(b) = else_branch {
                    stream_body(b, socket)?
                }
            }
            Stmt::Block(b) => stream_body(b, socket)?,
            Stmt::Expr(Expr::Call { callee, args }) if callee == "#produce" && socket.is_none() => {
                if let [
                    Expr::MethodCall {
                        receiver,
                        method,
                        args,
                        ..
                    },
                ] = args.as_slice()
                    && method == "event"
                    && matches!(&**receiver,Expr::Variable{name,..} if name=="Sse")
                {
                    *stmt = checked(invoke("nx_sse_event", args.clone()));
                } else {
                    *stmt = checked(invoke("nx_sse_emit", args.clone()));
                }
            }
            Stmt::Expr(Expr::Call { callee, args }) if callee == "#await" && socket.is_some() => {
                if let [
                    Expr::MethodCall {
                        receiver,
                        method,
                        args,
                        ..
                    },
                ] = args.as_slice()
                    && matches!(method.as_str(), "send" | "sendBytes")
                    && matches!(&**receiver,Expr::Variable{name,..} if Some(name.as_str())==socket)
                {
                    *stmt = checked(invoke(
                        if method == "sendBytes" {
                            "nx_ws_send_bytes"
                        } else {
                            "nx_ws_send"
                        },
                        args.clone(),
                    ))
                }
            }
            _ => {}
        }
    }
    Ok(())
}
fn stream(m: &mut crate::ast::MethodDecl, kind: &str) -> Result<(), String> {
    if !m.is_async || m.decorators.iter().any(|d| d.name == "Transactional") {
        return Err("長時間配信は async を指定し、トランザクションの外で開始してください".into());
    }
    let socket = match kind {
        "sse" if m.return_type_name.as_deref() == Some("AsyncStream<string>") => None,
        "websocket" if m.params.len() == 1 && m.params[0].type_name == "WebSocketConnection" => {
            Some(m.params.remove(0).name)
        }
        _ => {
            return Err(
                "SSE は AsyncStream<string>、WebSocket は WebSocketConnection 引数が必要です"
                    .into(),
            );
        }
    };
    stream_body(&mut m.body, socket.as_deref())?;
    let start = if socket.is_some() {
        "nx_ws_start"
    } else {
        "nx_sse_start"
    };
    m.body.stmts.insert(0, checked(invoke(start, vec![])));
    if socket.is_some() {
        m.body.stmts.push(Stmt::Expr(invoke("nx_ws_close", vec![])));
    }
    m.body.stmts.push(Stmt::Return(response(
        204.,
        Expr::String(String::new()),
        false,
    )));
    m.body.spans.insert(0, Default::default());
    m.body.spans.resize(m.body.stmts.len(), Default::default());
    m.return_type_name = Some("Future<HttpResponse>".into());
    Ok(())
}
