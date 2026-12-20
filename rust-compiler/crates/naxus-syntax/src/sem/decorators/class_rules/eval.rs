use super::{Classes, Imports, Policies, provider};
use crate::ast::{Block, ClassDecl, CtorParam, Expr, MethodDecl, SourceSpan, Stmt, StructDecl};
use crate::sem::decorators::is_decorator_definition_class;
use std::collections::HashMap;

#[derive(Clone)]
pub(super) enum Value {
    Classes(Vec<String>),
    Methods(Vec<String>, String),
}

pub(super) struct Context<'a> {
    pub classes: &'a Classes,
    pub structs: &'a HashMap<String, StructDecl>,
    pub imports: &'a Imports,
    pub policies: &'a mut Policies,
    pub target: &'a mut ClassDecl,
    pub definition: &'a ClassDecl,
    pub args: &'a [Expr],
    pub argument: &'a str,
    pub tag: &'a str,
    pub span: Option<SourceSpan>,

    pub locals: HashMap<String, Value>,
}

impl Context<'_> {
    fn name(&self, expr: &Expr) -> Result<String, String> {
        let expr = if let Expr::Field { object, field } = expr {
            if !matches!(object.as_ref(), Expr::This) {
                return Err("デコレータ引数には this を使ってください".into());
            }
            self.definition
                .ctor_params
                .iter()
                .zip(self.args)
                .find(|(p, _)| p.type_name == "ClassRef" && p.name == *field)
                .map(|(_, v)| v)
                .ok_or_else(|| format!("ClassRef 引数 {field} がありません"))?
        } else {
            expr
        };
        match expr {
            Expr::Variable { name, .. }
                if self
                    .classes
                    .get(name)
                    .is_some_and(|c| provider(c) || is_decorator_definition_class(c)) =>
            {
                Ok(name.clone())
            }
            _ => Err("class またはデコレータ名が必要です（import を確認してください）".into()),
        }
    }
    fn selected(&mut self, expr: &Expr) -> Result<Vec<String>, String> {
        match self.eval(expr)? {
            Value::Classes(names) => Ok(names),
            _ => Err("class の集合が必要です".into()),
        }
    }

    fn eval(&mut self, expr: &Expr) -> Result<Value, String> {
        if let Expr::Variable { name, .. } = expr {
            if name == self.argument {
                return Ok(Value::Classes(vec![self.target.name.clone()]));
            }
            return self
                .locals
                .get(name)
                .cloned()
                .ok_or_else(|| format!("compose の未定義変数: {name}"));
        }
        let Expr::MethodCall {
            receiver,
            method,
            args,
            type_args,
            ..
        } = expr
        else {
            return Err("ClassRef の式が必要です".into());
        };
        if !type_args.is_empty() {
            return Err("ClassRef の操作に型引数は使えません".into());
        }
        let on_target = matches!(receiver.as_ref(),Expr::Variable{name,..} if name==self.argument);
        let names = match (method.as_str(), args.as_slice()) {
            ("getImports", []) if on_target => self
                .imports
                .get(&self.target.name)
                .into_iter()
                .flatten()
                .filter(|n| self.classes.get(*n).is_some_and(provider))
                .cloned()
                .collect(),
            ("getDependencies", []) if on_target => self
                .target
                .ctor_params
                .iter()
                .filter(|p| self.classes.get(&p.type_name).is_some_and(provider))
                .map(|p| p.type_name.clone())
                .collect(),
            ("classesWith", [tag]) | ("withDecorator", [tag]) => {
                let tag = self.name(tag)?;
                if !is_decorator_definition_class(&self.classes[&tag]) {
                    return Err(format!("{tag} はデコレータ定義ではありません"));
                }
                let mut list = if method == "classesWith" {
                    if !on_target || self.target.name != "App" {
                        return Err("classesWith は App の規則専用です".into());
                    }
                    let mut all = self
                        .classes
                        .values()
                        .filter(|c| provider(c))
                        .map(|c| c.name.clone())
                        .collect::<Vec<_>>();
                    all.sort();
                    all
                } else {
                    self.selected(receiver)?
                };
                list.retain(|n| self.policies.tagged(&self.classes[n], &tag));
                self.policies
                    .used
                    .extend(list.iter().map(|n| (n.clone(), tag.clone())));
                list
            }
            ("getMethods", [Expr::String(name)]) => {
                return Ok(Value::Methods(self.selected(receiver)?, name.clone()));
            }
            _ => return Err(format!("ClassRef の式が不正です: {method}")),
        };
        Ok(Value::Classes(names))
    }

    pub fn run(&mut self, body: &Block) -> Result<(), String> {
        for stmt in &body.stmts {
            match stmt {
                Stmt::Let {
                    name,
                    type_ann: None,
                    init: Some(value),
                } => {
                    let val = self.eval(value)?;
                    if name == self.argument || self.locals.insert(name.clone(), val).is_some() {
                        return Err(format!("変数の重複: {name}"));
                    }
                }
                Stmt::Expr(Expr::MethodCall {
                    receiver,
                    method,
                    args,
                    type_args,
                    ..
                }) if type_args.is_empty() => {
                    let direct =
                        matches!(receiver.as_ref(),Expr::Variable{name,..} if name==self.argument);
                    match (method.as_str(), args.as_slice()) {
                        ("inject", [list]) if direct => {
                            for name in self.selected(list)? {
                                let count = self
                                    .target
                                    .ctor_params
                                    .iter()
                                    .filter(|p| p.type_name == name)
                                    .count();
                                if count > 1 {
                                    return Err(format!("{name} の注入先が曖昧です"));
                                }
                                if count == 0 {
                                    self.target.ctor_params.push(CtorParam {
                                        name: format!(".di.{}", self.target.ctor_params.len()),
                                        type_name: name,
                                        span: self.span,
                                    });
                                }
                            }
                        }
                        ("forwardOne", [Expr::String(name), expr]) if direct => {
                            let Value::Methods(owners, method) = self.eval(expr)? else {
                                return Err("forwardOne にはメソッドの集合が必要です".into());
                            };
                            self.forward(name, &owners, &method)?;
                        }
                        ("exclusive", [Expr::String(group)]) if direct => {
                            let rules = self
                                .policies
                                .rules
                                .entry(self.target.name.clone())
                                .or_default();
                            if let Some(prev) = rules.groups.insert(group.clone(), self.tag.into())
                            {
                                if prev != self.tag {
                                    return Err(format!("役割の競合: @{prev} と @{}", self.tag));
                                }
                            }
                        }
                        ("allowDependencies", _)
                        | ("forbidDependencies", _)
                        | ("requireDependency", [_])
                        | ("allowDependenciesWithEntryHooks", _) => {
                            if !direct
                                && (!matches!(receiver.as_ref(), Expr::MethodCall{method,..} if method=="classesWith"))
                            {
                                return Err(
                                    "依存制約は適用先または App の classesWith に指定してください"
                                        .into(),
                                );
                            }
                            let tags = args
                                .iter()
                                .map(|a| self.name(a))
                                .collect::<Result<Vec<_>, _>>()?;
                            for name in self.selected(receiver)? {
                                let rules = self.policies.rules.entry(name).or_default();
                                match method.as_str() {
                                    "requireDependency" => rules.require.push(tags[0].clone()),
                                    "forbidDependencies" => {
                                        rules.forbid.extend(tags.iter().cloned())
                                    }
                                    _ => rules.allow.push((
                                        tags.clone(),
                                        method == "allowDependenciesWithEntryHooks",
                                    )),
                                }
                            }
                        }
                        _ => return Err(format!("ClassRef の合成操作が不正です: {method}")),
                    }
                }
                _ => return Err("ClassRef の compose は let と合成操作のみ使用できます".into()),
            }
        }
        Ok(())
    }

    fn forward(&mut self, name: &str, owners: &[String], method: &str) -> Result<(), String> {
        if !name
            .chars()
            .next()
            .is_some_and(|c| c == '_' || c.is_ascii_alphabetic())
            || !name.chars().all(|c| c == '_' || c.is_ascii_alphanumeric())
        {
            return Err(format!("生成メソッド名が不正です: {name}"));
        }
        for owner in owners {
            let c = &self.classes[owner];
            let mut fields = self
                .target
                .ctor_params
                .iter()
                .filter(|p| p.type_name == *owner);
            let field = fields
                .next()
                .filter(|_| fields.next().is_none())
                .ok_or_else(|| format!("{owner} を1件だけ注入してください"))?;
            let mut found = false;
            for m in c.methods.iter().filter(|m| m.name == method) {
                found = true;
                let [param] = m.params.as_slice() else {
                    return Err(format!("{owner}.{method}: struct 引数が1個必要です"));
                };
                if !c.type_params.is_empty()
                    || !m.type_params.is_empty()
                    || param.is_variadic
                    || !self.structs.contains_key(&param.type_name)
                {
                    return Err(format!("{owner}.{method}: 固定の struct 引数が必要です"));
                }
                if self.target.methods.iter().any(|m| {
                    m.name == name
                        && matches!(m.params.as_slice(),[p] if p.type_name==param.type_name)
                }) {
                    return Err(format!(
                        "{}.{name}({}) が重複しています（{owner}.{method}）",
                        self.target.name, param.type_name
                    ));
                }
                let call = Expr::MethodCall {
                    receiver: Box::new(Expr::Field {
                        object: Box::new(Expr::This),
                        field: field.name.clone(),
                    }),
                    method: method.to_string(),
                    type_args: vec![],
                    span: self.span,
                    args: vec![Expr::Variable {
                        name: param.name.clone(),
                        span: self.span,
                    }],
                };
                let stmt = if m.return_type_name.as_deref() == Some("void") {
                    Stmt::Expr(call)
                } else {
                    Stmt::Return(call)
                };
                self.target.methods.push(MethodDecl {
                    is_async: false,
                    flow: false,
                    span: self.span,
                    name: name.into(),
                    type_params: vec![],
                    decorators: vec![],
                    params: m.params.clone(),
                    return_type_name: m.return_type_name.clone(),
                    body: Block {
                        spans: vec![self.span.unwrap_or_default()],
                        stmts: vec![stmt],
                    },
                });
            }
            if !found {
                return Err(format!("{owner} に {method} がありません"));
            }
        }
        Ok(())
    }
}
