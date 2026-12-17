// Each registration records a call site and an offset into its typed capture
// columns. Only the call sites are static. Repeated adds append distinct values.
use super::*;
use std::{cell::RefCell, rc::Rc};
#[derive(Clone)]
pub(super) struct HandlerList {
    pub(super) signature: String,
    tags: String,
    offsets: String,
    sites: Rc<RefCell<Vec<Site>>>,
}
#[derive(Clone)]
struct Site {
    closure: Closure,
    fields: Vec<(String, String)>,
}
fn list(name: String, kind: &str) -> Stmt {
    bind(
        name,
        Expr::New {
            type_name: "List".into(),
            type_args: vec![kind.into()],
            region: None,
            entries: vec![],
            struct_fields: vec![],
            field_map: None,
            span: None,
        },
        None,
    )
}
fn append(column: &str, value: Expr) -> Stmt {
    Stmt::Expr(method_call(var(column), "add", vec![value]))
}
fn read(column: &str, i: &str) -> Expr {
    Expr::Index {
        object: Box::new(var(column)),
        index: Box::new(var(i)),
    }
}
fn binary(a: Expr, op: &str, b: Expr) -> Expr {
    Expr::Binary {
        left: Box::new(a),
        op: op.into(),
        right: Box::new(b),
    }
}
impl Lower<'_> {
    pub(super) fn capture_type(&self, env: &Env, e: &Expr) -> Option<String> {
        Some(
            match e {
                Expr::Int(_) => "int",
                Expr::Number(_) => "double",
                Expr::Bool(_) => "boolean",
                Expr::String(_) => "string",
                Expr::Variable { name, .. } => return env.hints.get(name).cloned(),
                Expr::Binary { op, .. }
                    if matches!(
                        op.as_str(),
                        "==" | "!=" | "<" | "<=" | ">" | ">=" | "&&" | "||"
                    ) =>
                {
                    "boolean"
                }
                Expr::Binary { left, .. } => return self.capture_type(env, left),
                _ => return self.method(e)?.return_type_name,
            }
            .into(),
        )
    }
    pub(super) fn new_handlers(&mut self, signature: &str, out: &mut Vec<Stmt>) -> HandlerList {
        let tags = self.fresh();
        let offsets = self.fresh();
        out.push(list(tags.clone(), "int"));
        out.push(list(offsets.clone(), "int"));
        HandlerList {
            signature: signature.into(),
            tags,
            offsets,
            sites: Default::default(),
        }
    }
    pub(super) fn register(
        &mut self,
        list_ref: &HandlerList,
        closure: Closure,
        env: &Env,
        out: &mut Vec<Stmt>,
    ) -> Result<()> {
        let mut names = std::collections::BTreeSet::new();
        let mut writes = HashSet::new();
        let mut invalid = false;
        crate::visit::walk_stmts(&closure.body.stmts, &mut |e| match e {
            Expr::Variable { name, .. } if name != "console" && name != "Task" => {
                names.insert(name.clone());
            }
            Expr::Assign { name, .. } => {
                writes.insert(name.clone());
            }
            Expr::This => invalid = true,
            _ => {}
        });
        if invalid {
            return Err(err("保持する関数は this を捕捉できません"));
        }
        for p in &closure.params {
            names.remove(&p.name);
        }
        for stmt in &closure.body.stmts {
            if let Stmt::Let { name, .. } = stmt {
                names.remove(name);
            }
        }
        if writes
            .iter()
            .any(|n| env.hints.contains_key(n) && !closure.params.iter().any(|p| &p.name == n))
        {
            return Err(err("関数リストの捕捉値は読み取り専用です"));
        }
        let mut fields = vec![];
        for name in names {
            let kind = env.hints.get(&name).map(String::as_str).unwrap_or_default();
            if !matches!(kind, "int" | "double" | "boolean" | "string") {
                return Err(err(format!(
                    "関数リストに捕捉できない値です: {name}。所有するスカラーまたは文字列の型を明示してください"
                )));
            }
            let column = self.fresh();
            self.columns
                .entry(list_ref.tags.clone())
                .or_default()
                .push(list(column.clone(), kind));
            fields.push((name, column));
        }
        let mut sites = list_ref.sites.borrow_mut();
        out.push(append(&list_ref.tags, Expr::Int(sites.len() as i64)));
        let pos = fields.first().map_or(Expr::Int(0), |(_, col)| {
            method_call(var(col), "length", vec![])
        });
        out.push(append(&list_ref.offsets, pos));
        for (key, col) in &fields {
            out.push(append(col, var(closure.captures.get(key).unwrap_or(key))));
        }
        sites.push(Site { closure, fields });
        Ok(())
    }
    pub(super) fn dispatch(
        &mut self,
        list: &HandlerList,
        name: &str,
        body: &Block,
        env: &Env,
        out: &mut Vec<Stmt>,
    ) -> Result<()> {
        let sites = list.sites.borrow().clone();
        let i = self.fresh();
        let count = self.save(out, method_call(var(&list.tags), "length", vec![]), None);
        let mut lane = vec![];
        let tag = self.save(&mut lane, read(&list.tags, &i), None);
        let position = self.fresh();
        lane.push(bind(position.clone(), read(&list.offsets, &i), None));
        for (
            site,
            Site {
                mut closure,
                fields,
            },
        ) in sites.into_iter().enumerate()
        {
            let mut sub = env.clone();
            let mut branch = vec![];
            for (field, col) in fields {
                let local = self.fresh();
                branch.push(bind(local.clone(), read(&col, &position), None));
                closure.captures.insert(field, local);
            }
            sub.functions.insert(name.into(), closure);
            let mut b = body.clone();
            self.block(&mut b, &mut sub)?;
            branch.extend(b.stmts);
            lane.push(Stmt::If {
                cond: binary(tag.clone(), "==", Expr::Int(site as i64)),
                then_branch: block(branch),
                else_branch: None,
            });
        }
        out.push(Stmt::For {
            init: Some(Box::new(bind(i.clone(), Expr::Int(0), None))),
            cond: Some(binary(var(&i), "<", count)),
            step: Some(Expr::Assign {
                name: i.clone(),
                value: Box::new(binary(var(&i), "+", Expr::Int(1))),
            }),
            body: block(lane),
        });
        Ok(())
    }
}
