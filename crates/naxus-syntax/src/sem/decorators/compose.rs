//! Evaluate a decorator's compose(target: MethodRef) at resolution time.
//! Only the resulting ordinary calls survive. No runtime metadata or callback ABI.

mod value;
pub(super) use value::validate_method_arg;

use super::{
    DecoratorApplication, DecoratorArtifacts, DecoratorSite, is_decorator_definition_class,
    validate_const_arg,
};
use crate::ast::{Block, ClassDecl, DeclKind, Decorator, Expr, MethodDecl, Stmt};
use std::collections::{HashMap, HashSet};
use value::Value;

#[derive(Debug, Clone, Default)]
pub struct CallComposition {
    pub span: Option<crate::ast::SourceSpan>,
    pub provider: String,
    pub typed_errors: Vec<(String, String)>,
    pub method_level: bool,
    pub innermost: bool,
    pub error: Vec<Expr>,
    pub before: Vec<Expr>,
    pub after: Vec<Expr>,
}

impl CallComposition {
    /// Ordered (provider, hook symbol, error type) for both graph and codegen.
    pub fn recovery_order(layers: &[Self]) -> Vec<(&str, &str, &str)> {
        let mut order = Vec::new();
        for local in [true, false] {
            for fallback in [false, true] {
                for layer in layers.iter().rev().filter(|l| l.method_level == local) {
                    for (hook, ty) in &layer.typed_errors {
                        if (ty == "Error") == fallback {
                            order.push((layer.provider.as_str(), hook.as_str(), ty.as_str()));
                        }
                    }
                }
            }
        }
        order
    }
}

type Classes = HashMap<String, ClassDecl>;
type Used = HashSet<(DecoratorSite, String)>;

pub(super) fn validate_definition(class: &ClassDecl) -> Result<(), String> {
    let mut methods = class.methods.iter().filter(|m| m.name == "compose");
    let Some(m) = methods.next() else {
        return Ok(());
    };
    if methods.next().is_some()
        || !m.type_params.is_empty()
        || !matches!(m.params.as_slice(), [p] if matches!(p.type_name.as_str(), "MethodRef" | "ClassRef") && !p.is_variadic)
        || !matches!(m.return_type_name.as_deref(), None | Some("void"))
    {
        return Err(format!(
            "@{}: compose(target: MethodRef) または compose(target: ClassRef) を一度だけ定義してください",
            class.name
        ));
    }
    Ok(())
}

fn is_entry(artifacts: &DecoratorArtifacts, class: &ClassDecl, target: &MethodDecl) -> bool {
    let class = class.name.as_str();
    let method = target.name.as_str();
    if class == "App" {
        return method == "run";
    }
    (method == "handle"
        && matches!(target.params.as_slice(), [p] if p.type_name == crate::HTTP_REQUEST_STRUCT))
        || artifacts.http_routes.get(class).is_some_and(|routes| {
            routes
                .iter()
                .any(|r| r.delegate_field.is_none() && r.handler_method == method)
        })
}

pub(super) fn plan(
    classes: &Classes,
    applications: &[DecoratorApplication],
    definitions: &HashMap<String, super::DecoratorDefinition>,
    artifacts: &mut DecoratorArtifacts,
) -> Result<Used, String> {
    let mut used = HashSet::new();
    for app in applications {
        let def = &classes[&app.decorator_name];
        let rule = def.methods.iter().find(|m| m.name == "compose");
        if rule.is_some_and(|r| r.params[0].type_name == "ClassRef") || def.decorators.len() > 1 {
            if !matches!(&app.site,DecoratorSite::Class{class_name} if classes[class_name].kind == DeclKind::Class)
            {
                let msg = format!(
                    "@{}: ClassRef の適用先は DI class です。メソッドには MethodRef を使ってください",
                    def.name
                );
                return Err(match &app.site {
                    DecoratorSite::Class { class_name }
                    | DecoratorSite::Method { class_name, .. } => {
                        classes[class_name].locate(app.span, msg)
                    }
                    _ => msg,
                });
            }
            used.insert((app.site.clone(), def.name.clone()));
            continue;
        }
        if rule.is_none() {
            continue;
        }
        let name = match &app.site {
            DecoratorSite::Class { class_name } | DecoratorSite::Method { class_name, .. } => {
                class_name
            }
            DecoratorSite::Struct { .. } => {
                return Err(format!("@{}: struct に呼び出しを合成できません", def.name));
            }
        };
        if classes[name].kind != DeclKind::Class {
            return Err(format!("@{}: 呼び出しの合成先は DI class です", def.name));
        }
        if definitions[&def.name]
            .meta
            .get("scope")
            .is_some_and(|s| s == "entry")
        {
            let class = &classes[name];
            let ok = class.methods.iter().any(|target| {
                let selected = match &app.site {
                    DecoratorSite::Method { method_name, .. } => method_name == &target.name,
                    _ => true,
                };
                selected && is_entry(artifacts, class, target)
            });
            if !ok {
                return Err(classes[name].locate(
                    app.span,
                    format!(
                        "@{}: {name} の適用先は App.run か HTTP の入口に限ります",
                        def.name
                    ),
                ));
            }
        }
        used.insert((app.site.clone(), def.name.clone()));
    }
    if used.is_empty() {
        return Ok(used);
    }

    for class in classes
        .values()
        .filter(|c| c.kind == DeclKind::Class && !is_decorator_definition_class(c))
    {
        // App and controller class annotations keep their entry-only extent.
        // An explicit annotation on an ordinary helper still wraps that call.
        let has_entry = class.methods.iter().any(|m| is_entry(artifacts, class, m));
        for target in &class.methods {
            let boundary = is_entry(artifacts, class, target);
            // A class decorator surrounds method decorators. Preserve source
            // order inside one decorator, including multiple after calls.
            let mut layers = Vec::new();
            let mut entries = Vec::new();
            let key = (class.name.clone(), target.name.clone());
            for (local, dec) in class
                .decorators
                .iter()
                .map(|d| (false, d))
                .chain(target.decorators.iter().map(|d| (true, d)))
            {
                let def = &classes[&dec.name];
                let Some(rule) = def.methods.iter().find(|m| m.name == "compose") else {
                    continue;
                };
                if rule.params[0].type_name == "ClassRef" {
                    continue;
                }
                let scope = definitions[&def.name].meta.get("scope").map(String::as_str);
                let interceptor = matches!(scope, Some("entry" | "interceptor"));
                if !boundary
                    && (scope == Some("entry")
                        || (scope == Some("interceptor") && !local && has_entry))
                {
                    continue;
                }
                let mut context = Context {
                    interceptor,
                    classes,
                    class,
                    target,
                    dec,
                    locals: HashMap::from([(
                        rule.params[0].name.clone(),
                        Value::Method(class, target),
                    )]),
                    calls: CallComposition::default(),
                    used: &mut used,
                };
                context.block(&rule.body).map_err(|e| {
                    class.locate(
                        dec.span,
                        format!("@{} → {}.{}: {e}", dec.name, class.name, target.name),
                    )
                })?;
                if interceptor {
                    let mut plan = context.calls;
                    plan.span = dec.span;
                    plan.method_level = local;
                    plan.innermost = definitions[&def.name]
                        .meta
                        .get("order")
                        .is_some_and(|v| v == "innermost");
                    let provider = &plan.provider;
                    if provider.is_empty() {
                        return Err(class.locate(
                            dec.span,
                            format!("@{}: Interceptor のフックがありません", def.name),
                        ));
                    }
                    if !classes[provider].decorators.iter().any(|d| {
                        definitions[&d.name]
                            .meta
                            .get("interceptor")
                            .is_some_and(|s| s == "true")
                    }) {
                        return Err(class.locate(
                            dec.span,
                            format!("{provider}: @Interceptor() の宣言が必要です"),
                        ));
                    }
                    let index = class
                        .ctor_params
                        .iter()
                        .position(|p| p.type_name == *provider)
                        .expect("call validates injection");
                    entries.push((local, index, plan));
                } else if !context.calls.before.is_empty() || !context.calls.after.is_empty() {
                    layers.push(context.calls);
                }
            }
            if !entries.is_empty() {
                entries.sort_by_key(|(local, index, _)| (*local, *index));
                let mut seen = HashSet::new();
                if entries
                    .iter()
                    .rev()
                    .skip(1)
                    .any(|(_, _, layer)| layer.innermost)
                {
                    return Err(class.locate(
                        target.span,
                        format!(
                            "{}.{}: 一番内側のフックをコンストラクタの最後に注入してください",
                            class.name, target.name
                        ),
                    ));
                }
                for (_, _, plan) in entries {
                    if !seen.insert(plan.provider.clone()) {
                        return Err(class.locate(
                            plan.span,
                            format!(
                                "{}.{}: Interceptor {} が重複しています",
                                class.name, target.name, plan.provider
                            ),
                        ));
                    }
                    if boundary {
                        artifacts.entries.entry(key.clone()).or_default().push(plan);
                    } else {
                        artifacts
                            .method_hooks
                            .entry(key.clone())
                            .or_default()
                            .push(plan);
                    }
                }
            }
            if layers.is_empty() {
                continue;
            }
            if !target.type_params.is_empty() {
                return Err(format!(
                    "{}.{}: コンパイル時専用メソッドには呼び出しを合成できません",
                    class.name, target.name
                ));
            }
            let mut calls = CallComposition::default();
            for layer in &mut layers {
                calls.before.append(&mut layer.before);
            }
            for layer in layers.into_iter().rev() {
                calls.after.extend(layer.after);
            }
            artifacts
                .compositions
                .insert((class.name.clone(), target.name.clone()), calls);
        }
    }
    if let Some(global) = artifacts.entries.get(&("App".into(), "run".into())) {
        for ((c, m), layers) in &artifacts.entries {
            if c == "App" {
                continue;
            }
            if let Some(inner) = global.iter().find(|g| g.innermost) {
                return Err(classes["App"].locate(
                    inner.span,
                    format!(
                        "{c}.{m}: 一番内側のフック {} は対象ルートに指定してください",
                        inner.provider
                    ),
                ));
            }
            for layer in layers {
                if global.iter().any(|g| g.provider == layer.provider) {
                    return Err(classes[c].locate(
                        layer.span,
                        format!(
                            "{c}.{m}: App と Interceptor {} が重複しています",
                            layer.provider
                        ),
                    ));
                }
            }
        }
    }
    Ok(used)
}

struct Context<'a, 'u> {
    interceptor: bool,
    classes: &'a Classes,
    class: &'a ClassDecl,
    target: &'a MethodDecl,
    dec: &'a Decorator,
    locals: HashMap<String, Value<'a>>,
    calls: CallComposition,
    used: &'u mut Used,
}

impl Context<'_, '_> {
    fn block(&mut self, block: &Block) -> Result<(), String> {
        let mut bindings = Vec::new();
        for stmt in &block.stmts {
            match stmt {
                Stmt::Let {
                    name,
                    type_ann,
                    init: Some(expr),
                } => {
                    if self.locals.contains_key(name) {
                        return Err(format!("compose の変数 `{name}` が重複しています"));
                    }
                    let value = self.eval(expr)?;
                    if let Some(ty) = type_ann {
                        if !ty.type_args.is_empty() || ty.name != value.kind() {
                            return Err(format!(
                                "`{name}` の型が違います（期待 {}、実際 {}）",
                                ty.name,
                                value.kind()
                            ));
                        }
                    }
                    self.locals.insert(name.clone(), value);
                    bindings.push(name);
                }
                Stmt::If {
                    cond,
                    then_branch,
                    else_branch,
                } => {
                    let Value::Literal(Expr::Bool(test)) = self.eval(cond)? else {
                        return Err("compose の if 条件には boolean が必要です".into());
                    };
                    if test {
                        self.block(then_branch)?;
                    } else if let Some(other) = else_branch {
                        self.block(other)?;
                    }
                }
                Stmt::Expr(Expr::MethodCall {
                    receiver,
                    method,
                    args,
                    type_args,
                    ..
                }) if type_args.is_empty()
                    && matches!(method.as_str(), "before" | "after" | "error") =>
                {
                    let Value::Method(owner, target) = self.eval(receiver)? else {
                        return Err(format!("{method} の受け手には MethodRef が必要です"));
                    };
                    if owner.name != self.class.name || target.name != self.target.name {
                        return Err("compose の適用先以外のメソッドは変更できません".into());
                    }
                    let is_error = method == "error";
                    if is_error && !self.interceptor {
                        return Err(
                            "error には scope が interceptor または entry のデコレータが必要です"
                                .into(),
                        );
                    }
                    let Some((first, rest)) = args.split_first() else {
                        return Err("フックの第 1 引数には MethodRef が必要です".into());
                    };
                    match self.eval(first)? {
                        Value::Method(owner, hook) => self.register(owner, hook, rest, method)?,
                        Value::Overloads(owner, hooks) if is_error && rest.is_empty() => {
                            for hook in hooks {
                                self.register(owner, hook, rest, method)?;
                            }
                        }
                        Value::Overloads(owner, hooks) => {
                            let types = rest
                                .iter()
                                .map(|arg| self.eval(arg).map(|v| v.kind()))
                                .collect::<Result<Vec<_>, _>>()?;
                            let hook = hooks
                                .into_iter()
                                .find(|h| {
                                    h.params
                                        .iter()
                                        .map(|p| p.type_name.as_str())
                                        .eq(types.iter().copied())
                                })
                                .ok_or_else(|| {
                                    format!("{} に引数の型と一致するフックがありません", owner.name)
                                })?;
                            self.register(owner, hook, rest, method)?;
                        }
                        _ => return Err("フックの第 1 引数には MethodRef が必要です".into()),
                    }
                }
                _ => {
                    return Err(
                        "compose では let、if、対象の before / after / error だけを使えます".into(),
                    );
                }
            }
        }
        for key in bindings {
            self.locals.remove(key);
        }
        Ok(())
    }

    fn register(
        &mut self,
        owner: &ClassDecl,
        hook: &MethodDecl,
        rest: &[Expr],
        operation: &str,
    ) -> Result<(), String> {
        if self.interceptor {
            if !self.calls.provider.is_empty() && self.calls.provider != owner.name {
                return Err(
                    "1 つのフック用デコレータは 1 つの Interceptor 型を指定してください".into(),
                );
            }
            self.calls.provider = owner.name.clone();
        }
        let mut fields = self
            .class
            .ctor_params
            .iter()
            .filter(|p| p.type_name == owner.name);
        let field = fields
            .next()
            .filter(|_| fields.next().is_none())
            .ok_or_else(|| {
                format!(
                    "{} をコンストラクタに 1 回だけ直接注入してください",
                    owner.name
                )
            })?;
        if hook.params.iter().any(|p| p.is_variadic) || !hook.type_params.is_empty() {
            return Err(format!(
                "{}.{}: 可変長・ジェネリックの呼び出しは合成できません",
                owner.name, hook.name
            ));
        }
        if operation == "error" && hook.params.len() == 1 && rest.is_empty() {
            self.calls
                .typed_errors
                .push((hook.name.clone(), hook.params[0].type_name.clone()));
            return Ok(());
        }
        if rest.len() != hook.params.len() {
            return Err(format!(
                "{}.{} の引数は {} 個です（いま: {}）",
                owner.name,
                hook.name,
                hook.params.len(),
                rest.len()
            ));
        }
        let mut values = Vec::new();
        for (expr, param) in rest.iter().zip(&hook.params) {
            let value = self.eval(expr)?;
            let Value::Literal(literal) = value else {
                return Err(format!("{} は実行時の引数に渡せません", value.kind()));
            };
            validate_const_arg(&literal, &param.type_name)
                .map_err(|e| format!("{}.{} 引数 {}: {e}", owner.name, hook.name, param.name))?;
            values.push(literal);
        }
        let call = Expr::MethodCall {
            receiver: Box::new(Expr::Field {
                object: Box::new(Expr::This),
                field: field.name.clone(),
            }),
            method: hook.name.clone(),
            args: values,
            type_args: vec![],
            span: None,
        };
        match operation {
            "before" => self.calls.before.push(call),
            "after" => self.calls.after.push(call),
            "error" => self.calls.error.push(call),
            _ => unreachable!(),
        }
        Ok(())
    }
}
