//! References never escape compilation. Their identities come from declarations,
//! including the owner of each method, not from strings supplied by the program.

use super::{
    ClassDecl, Classes, Context, DeclKind, Decorator, DecoratorSite, Expr, MethodDecl,
    is_decorator_definition_class,
};
use crate::sem::overload::source_name;

#[derive(Clone)]
pub(super) enum Value<'a> {
    Class(&'a ClassDecl),
    Overloads(&'a ClassDecl, Vec<&'a MethodDecl>),
    Method(&'a ClassDecl, &'a MethodDecl),
    Decorators(DecoratorSite, &'a [Decorator]),
    Annotation(&'a Decorator),
    Literal(Expr),
}

impl<'a> Value<'a> {
    pub(super) fn kind(&self) -> &'static str {
        match self {
            Self::Class(_) => "ClassRef",
            Self::Overloads(..) => "オーバーロードされたメソッド",
            Self::Method(..) => "MethodRef",
            Self::Decorators(..) => "Decorators",
            Self::Annotation(_) => "DecoratorRef",
            Self::Literal(Expr::Int(_)) => "int",
            Self::Literal(Expr::Number(_)) => "double",
            Self::Literal(Expr::Bool(_)) => "boolean",
            Self::Literal(Expr::String(_)) => "string",
            Self::Literal(_) => unreachable!("only primitive constants"),
        }
    }

    fn method(class: &'a ClassDecl, name: &str) -> Result<Self, String> {
        if class.kind != DeclKind::Class || is_decorator_definition_class(class) {
            return Err(format!("{} は実行時の class ではありません", class.name));
        }
        let mut methods = class
            .methods
            .iter()
            .filter(|m| source_name(&m.name) == name);
        let method = methods
            .next()
            .ok_or_else(|| format!("class {} にメソッド {name} がありません", class.name))?;
        if let Some(second) = methods.next() {
            let mut group = vec![method, second];
            group.extend(methods);
            return Ok(Self::Overloads(class, group));
        }
        Ok(Self::Method(class, method))
    }

    // Constructor arguments are evaluated in the application, not the rule's
    // lexical environment. A local with the same name must never capture one.
    fn constant(expr: &Expr, classes: &'a Classes) -> Result<Self, String> {
        match expr {
            Expr::Variable { name, .. } => classes
                .get(name)
                .filter(|c| c.kind == DeclKind::Class)
                .map(Self::Class)
                .ok_or_else(|| {
                    format!("class `{name}` を解決できません（import を確認してください）")
                }),
            Expr::Field { object, field } => {
                if let Expr::Variable { name, .. } = object.as_ref() {
                    if let Some(class) = classes.get(name) {
                        return Self::method(class, field);
                    }
                }
                Err("MethodRef は宣言済みの Class.method で指定してください".into())
            }
            Expr::Bool(_) | Expr::Int(_) | Expr::Number(_) | Expr::String(_) => {
                Ok(Self::Literal(expr.clone()))
            }
            _ => Err("compose で評価できない式です".into()),
        }
    }

    fn same(&self, other: &Self) -> Result<bool, String> {
        use Value::*;
        match (self, other) {
            (Class(a), Class(b)) => Ok(a.name == b.name),
            (Method(a, x), Method(b, y)) => Ok(a.name == b.name && x.name == y.name),
            (Literal(Expr::String(a)), Literal(Expr::String(b))) => Ok(a == b),
            (Literal(Expr::Int(a)), Literal(Expr::Int(b))) => Ok(a == b),
            (Literal(Expr::Bool(a)), Literal(Expr::Bool(b))) => Ok(a == b),
            (Literal(Expr::Number(a)), Literal(Expr::Number(b))) => Ok(a == b),
            _ => Err(format!(
                "compose で {} と {} は比較できません",
                self.kind(),
                other.kind()
            )),
        }
    }
}

pub(in crate::sem::decorators) fn validate_method_arg(
    expr: &Expr,
    classes: &Classes,
) -> Result<(), String> {
    match Value::constant(expr, classes)? {
        Value::Method(..) => Ok(()),
        _ => Err("MethodRef は Class.method で指定してください".into()),
    }
}

impl<'a> Context<'a, '_> {
    pub(super) fn eval(&mut self, expr: &Expr) -> Result<Value<'a>, String> {
        use Value::*;
        match expr {
            Expr::This => Ok(Annotation(self.dec)),
            Expr::Variable { name, .. } if self.locals.contains_key(name) => {
                Ok(self.locals[name].clone())
            }
            Expr::Field { object, field } => match self.eval(object)? {
                Class(c) if field == "name" => Ok(Literal(Expr::String(c.name.clone()))),
                Class(c) => Value::method(c, field),
                Method(c, _) if field == "owner" => Ok(Class(c)),
                Method(_, m) if field == "name" => {
                    Ok(Literal(Expr::String(source_name(&m.name).into())))
                }
                Decorators(_, items) if field == "length" => {
                    Ok(Literal(Expr::Int(items.len() as i64)))
                }
                Annotation(dec) => {
                    let def = &self.classes[&dec.name];
                    let arg = def
                        .ctor_params
                        .iter()
                        .zip(&dec.args)
                        .find(|(p, _)| p.name == *field)
                        .map(|(_, arg)| arg)
                        .ok_or_else(|| {
                            format!("@{} の引数 `{field}` が見つかりません", dec.name)
                        })?;
                    Value::constant(arg, self.classes)
                }
                value => Err(format!(
                    "{} にフィールド {field} はありません",
                    value.kind()
                )),
            },
            Expr::MethodCall {
                receiver,
                method,
                args,
                type_args,
                ..
            } if type_args.is_empty() => {
                let receiver = self.eval(receiver)?;
                match (receiver, method.as_str(), args.as_slice()) {
                    (Annotation(dec), "getType", []) => Ok(Class(&self.classes[&dec.name])),
                    // @decorator() itself has no user-defined class or constructor.
                    (Class(c), "getDecorators", []) if is_decorator_definition_class(c) => {
                        Err("デコレータ定義 class 自体のメタデコレータは参照できません".into())
                    }
                    (Class(c), "getDecorators", []) => Ok(Decorators(
                        DecoratorSite::Class {
                            class_name: c.name.clone(),
                        },
                        &c.decorators,
                    )),
                    (Method(c, m), "getDecorators", []) => Ok(Decorators(
                        DecoratorSite::Method {
                            class_name: c.name.clone(),
                            method_name: m.name.clone(),
                        },
                        &m.decorators,
                    )),
                    (Class(c), "hasMethod", [name]) => {
                        let Literal(Expr::String(name)) = self.eval(name)? else {
                            return Err("hasMethod には string が必要です".into());
                        };
                        Ok(Literal(Expr::Bool(
                            c.methods.iter().any(|m| source_name(&m.name) == name),
                        )))
                    }
                    (Class(c), "getMethod", [name]) => {
                        let Literal(Expr::String(name)) = self.eval(name)? else {
                            return Err("getMethod の引数には string が必要です".into());
                        };
                        Value::method(c, &name)
                    }
                    (Decorators(site, items), "has" | "get", [key]) => {
                        let Class(def) = self.eval(key)? else {
                            return Err(
                                "has / get にはデコレータ定義 class を指定してください".into()
                            );
                        };
                        if !is_decorator_definition_class(def) {
                            return Err(format!("{} はデコレータ定義ではありません", def.name));
                        }
                        let mut matches = items.iter().filter(|d| d.name == def.name);
                        let first = matches.next();
                        self.used.insert((site, def.name.clone()));
                        if method == "has" {
                            return Ok(Literal(Expr::Bool(first.is_some())));
                        }
                        if matches.next().is_some() {
                            return Err(format!(
                                "@{} が複数あるため get で選択できません",
                                def.name
                            ));
                        }
                        first
                            .map(Annotation)
                            .ok_or_else(|| format!("@{} が適用されていません", def.name))
                    }
                    (value, _, _) => Err(format!(
                        "compose で {}.{method} は呼び出せません（引数も確認してください）",
                        value.kind()
                    )),
                }
            }
            Expr::Index { object, index } => {
                let (Decorators(site, items), Literal(Expr::Int(i))) =
                    (self.eval(object)?, self.eval(index)?)
                else {
                    return Err("デコレータ一覧の添字には int が必要です".into());
                };
                let dec = usize::try_from(i)
                    .ok()
                    .and_then(|i| items.get(i))
                    .ok_or_else(|| format!("デコレータの添字 {i} は範囲外です"))?;
                self.used.insert((site, dec.name.clone()));
                Ok(Annotation(dec))
            }
            Expr::Binary { op, left, right } if op == "==" || op == "!=" => {
                let same = self.eval(left)?.same(&self.eval(right)?)?;
                Ok(Literal(Expr::Bool(same == (op == "=="))))
            }
            _ => Value::constant(expr, self.classes),
        }
    }
}
