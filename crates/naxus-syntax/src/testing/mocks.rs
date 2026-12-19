//! Compile literal argument/return rules into the test graph. Never fall
//! through to a real provider, even when the call has no matching rule.
use super::*;
use std::collections::BTreeMap;

struct Rule {
    case: Option<usize>,
    target: String,
    method: String,
    args: Vec<Expr>,
    value: Option<Stmt>,
    line: u32,
}

fn scalar(value: &Expr) -> bool {
    matches!(
        value,
        Expr::String(_) | Expr::Bool(_) | Expr::Int(_) | Expr::Number(_) | Expr::Null
    )
}
fn fixture(value: &Expr) -> bool {
    match value {
        Expr::New {
            region: None,
            entries,
            struct_fields,
            field_map: None,
            ..
        } if entries.is_empty() => struct_fields.iter().all(|(_, value)| fixture(value)),
        Expr::StructLit { fields, .. } | Expr::AnonStructLit { fields } => {
            fields.iter().all(|(_, value)| fixture(value))
        }
        Expr::ArrayLit { elements } => elements.iter().all(fixture),
        v => scalar(v),
    }
}

// An unexpected call exits the child. Supply an unreachable typed return
// for the ordinary compiler, even when a test only verifies zero calls.
fn default_return(m: &MethodDecl) -> Option<Stmt> {
    let name = m.return_type_name.as_deref()?;
    let ty = name
        .strip_prefix("Future<")
        .and_then(|s| s.strip_suffix('>'))
        .unwrap_or(name);
    Some(Stmt::Return(match ty {
        "int" => Expr::Int(0),
        "double" => Expr::Number(0.),
        "bool" => Expr::Bool(false),
        "string" => Expr::String(String::new()),
        _ => return None,
    }))
}

#[derive(Default)]
pub struct Mocks {
    types: BTreeMap<String, String>,
    rules: Vec<Rule>,
}

impl Mocks {
    pub fn register(&mut self, field: &str, ty: &str) -> Result<()> {
        if self.contains(ty) {
            return Err(format!("{ty}: モックの重複"));
        }
        self.types.insert(field.into(), ty.into());
        Ok(())
    }
    pub fn contains(&self, ty: &str) -> bool {
        self.types.values().any(|s| s == ty)
    }
    pub fn configure(
        &mut self,
        cls: &mut ClassDecl,
        cases: &[Case],
        fixtures: &BTreeSet<String>,
        path: &Path,
    ) -> Result<()> {
        for m in &mut cls.methods {
            let case = cases.iter().position(|c| c.method == m.name);
            let mut stmts = vec![];
            let mut spans = vec![];
            for (i, mut stmt) in std::mem::take(&mut m.body.stmts).into_iter().enumerate() {
                let span = m.body.spans.get(i).copied().unwrap_or_default();
                if let Stmt::Expr(Expr::MethodCall {
                    receiver,
                    method: action,
                    args: values,
                    ..
                }) = &stmt
                    && let Expr::MethodCall {
                        receiver,
                        method: operation,
                        args: calls,
                        ..
                    } = receiver.as_ref()
                    && named(receiver, "Mock")
                {
                    let error = || {
                        format!(
                            "{}:{}: Mock.when(this.field.method(...)).thenReturn(value) または Mock.verify(...).times(n) を指定してください",
                            path.display(),
                            span.line
                        )
                    };
                    let [
                        Expr::MethodCall {
                            receiver,
                            method,
                            args,
                            ..
                        },
                    ] = &calls[..]
                    else {
                        return Err(error());
                    };
                    let Expr::Field { object, field } = receiver.as_ref() else {
                        return Err(error());
                    };
                    if !matches!(object.as_ref(), Expr::This) {
                        return Err(error());
                    }
                    let target = self
                        .types
                        .get(field)
                        .ok_or_else(|| format!("{field}: @Mock() が必要です"))?
                        .clone();
                    let verify = match (operation.as_str(), action.as_str()) {
                        ("when", "thenReturn" | "thenThrow") => false,
                        ("verify", "times") => true,
                        _ => return Err(error()),
                    };
                    let [value] = values.as_slice() else {
                        return Err(error());
                    };
                    if !args.iter().all(scalar) || !fixture(value) {
                        return Err(format!(
                            "{}:{}: モックにはリテラルを指定してください",
                            path.display(),
                            span.line
                        ));
                    }
                    if case.is_none() && (!fixtures.contains(&m.name) || verify) {
                        return Err(error());
                    }
                    if verify && !matches!(value,Expr::Int(n) if *n>=0) {
                        return Err(error());
                    }
                    let index = self.rules.len();
                    if index >= 4096 {
                        return Err("モックのルール数は 4096 件までです".into());
                    }
                    self.rules.push(Rule {
                        case,
                        target,
                        method: method.clone(),
                        args: args.clone(),
                        value: (!verify).then(|| {
                            if action == "thenThrow" {
                                Stmt::Throw(value.clone())
                            } else {
                                Stmt::Return(value.clone())
                            }
                        }),
                        line: span.line,
                    });
                    if !verify {
                        continue;
                    }
                    stmt = Stmt::If {
                        cond: comparison(
                            call("nx_test_hits", vec![Expr::Int(index as i64)]),
                            "!=",
                            value.clone(),
                        ),
                        then_branch: block(
                            vec![fail(format!(
                                "{}:{}: Mock.verify {}.{} failed",
                                path.display(),
                                span.line,
                                field,
                                method
                            ))],
                            span,
                        ),
                        else_branch: None,
                    };
                }
                stmts.push(stmt);
                spans.push(span);
            }
            m.body = Block { stmts, spans };
        }
        Ok(())
    }

    pub fn replace(&self, c: &mut ClassDecl) -> Result<()> {
        if !self.contains(&c.name) {
            return Ok(());
        }
        c.ctor_params.clear();
        c.instance_fields.clear();
        c.decorators.clear();
        for rule in self.rules.iter().filter(|r| r.target == c.name) {
            if c.methods
                .iter()
                .filter(|m| m.name == rule.method && m.params.len() == rule.args.len())
                .count()
                != 1
            {
                return Err(format!(
                    "{}:{}: {} の引数またはオーバーロードを確認してください",
                    c.name, rule.line, rule.method
                ));
            }
        }
        c.methods.retain(|m| {
            default_return(m).is_some()
                || self.rules.iter().any(|r| {
                    r.target == c.name && r.method == m.name && m.params.len() == r.args.len()
                })
        });
        for m in &mut c.methods {
            m.decorators.clear();
            let span = m.span.unwrap_or_default();
            let mut body = vec![];
            let mut fallback = default_return(m);
            let rules = self.rules.iter().enumerate().filter(|(_, r)| {
                r.target == c.name && r.method == m.name && r.args.len() == m.params.len()
            });
            // Count matching calls first, then prefer per-case rules over common fixtures.
            for (id, r) in rules
                .clone()
                .filter(|(_, r)| r.value.is_none())
                .chain(
                    rules
                        .clone()
                        .filter(|(_, r)| r.value.is_some() && r.case.is_some()),
                )
                .chain(rules.filter(|(_, r)| r.value.is_some() && r.case.is_none()))
            {
                let mut step = if let Some(value) = &r.value {
                    fallback = Some(value.clone());
                    value.clone()
                } else {
                    Stmt::Expr(call("nx_test_hit", vec![Expr::Int(id as i64)]))
                };
                for (param, arg) in m.params.iter().zip(&r.args).rev() {
                    step = Stmt::If {
                        cond: comparison(
                            Expr::Variable {
                                name: param.name.clone(),
                                span: Some(span),
                            },
                            "==",
                            arg.clone(),
                        ),
                        then_branch: block(vec![step], span),
                        else_branch: None,
                    };
                }
                if let Some(id) = r.case {
                    step = Stmt::If {
                        cond: comparison(call("nx_test_id", vec![]), "==", Expr::Int(id as i64)),
                        then_branch: block(vec![step], span),
                        else_branch: None,
                    }
                }
                body.push(step)
            }
            body.push(Stmt::Expr(call(
                "nx_test_unstubbed",
                vec![Expr::String(format!("{}.{}", c.name, m.name))],
            )));
            let value =
                fallback.ok_or_else(|| format!("{}.{}: thenReturn が必要です", c.name, m.name))?;
            body.push(value);
            m.body = block(body, span);
        }
        Ok(())
    }
}
