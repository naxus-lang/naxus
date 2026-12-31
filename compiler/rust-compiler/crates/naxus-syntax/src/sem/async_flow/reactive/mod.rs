//! Lexical multicast. A block owns its registration sites. Cloning the lowering
//! environment for a child block inherits the same runtime flags, while sites
//! added in that block disappear on every exit (including throw and return).
use super::*;

mod callbacks;
mod delivery;
mod pipeline;
mod subscription;

#[derive(Clone, Default)]
pub(super) struct Scope {
    sources: HashMap<String, Source>,
    views: HashMap<String, Pipeline>,
    handles: HashMap<String, String>,
    moved: HashSet<String>,
}
#[derive(Clone)]
struct Source {
    item: String,
    closed: String,
    failure: Option<(String, String)>,
    capacity: Option<usize>,
    sites: Vec<Site>,
}
#[derive(Clone)]
struct Pipeline {
    source: String,
    inputs: Vec<(String, String)>,
    latest: bool,
    batch: Option<(Closure, i64)>,
    timing: Option<(bool, i64)>,
    ops: Vec<Op>,
}
#[derive(Clone)]
enum Op {
    Map(Closure),
    Await(Closure),
    Filter(Closure),
    Take(i64),
    Distinct,
}
#[derive(Clone)]
pub(super) struct Site {
    pub(super) queue: Option<buffer::Buffer>,
    pub(super) stream: bool,
    pub(super) active: String,
    timing: Option<Timing>,
    borrowed: bool,
    terminals: Vec<String>,
    latest: Vec<(String, String, String)>,
    index: usize,
    distinct: Option<(String, String)>,
    next: Option<Closure>,
    complete: Option<Closure>,
    error: Option<Closure>,
    pipeline: Vec<(Op, Option<String>)>,
}

pub(super) fn moved_outer(parent: Option<&Scope>, child: &Env) -> bool {
    matches!((parent, child.reactive.as_deref()), (Some(a), Some(b))
        if a.handles.keys().any(|n| b.moved.contains(n)))
}

pub(super) fn assign(name: &str, value: Expr) -> Stmt {
    Stmt::Expr(Expr::Assign {
        name: name.into(),
        value: Box::new(value),
    })
}
pub(super) fn binary(a: Expr, op: &str, b: Expr) -> Expr {
    Expr::Binary {
        left: Box::new(a),
        op: op.into(),
        right: Box::new(b),
    }
}
pub(super) fn guard(cond: Expr, body: Vec<Stmt>) -> Stmt {
    Stmt::If {
        cond,
        then_branch: block(body),
        else_branch: None,
    }
}
fn open(closed: &str) -> Expr {
    binary(var(closed), "==", Expr::Bool(false))
}
fn variable(e: &Expr) -> Option<&str> {
    if let Expr::Variable { name, .. } = e {
        Some(name)
    } else {
        None
    }
}
fn scalar_default(t: &str) -> Result<Expr> {
    Ok(match t {
        "int" => Expr::Int(0),
        "boolean" => Expr::Bool(false),
        "double" => Expr::Number(0.),
        "string" => Expr::String(String::new()),
        _ => {
            return Err(err(
                "Subject の要素型は int, double, boolean, string に対応します",
            ));
        }
    })
}
fn raise(code: &str) -> Stmt {
    Stmt::Throw(Expr::New {
        type_name: "ReactiveError".into(),
        type_args: vec![],
        region: None,
        entries: vec![],
        struct_fields: vec![("code".into(), var(code))],
        field_map: None,
        span: None,
    })
}
impl Scope {
    pub(super) fn cancel_since(&self, start: usize, out: &mut Vec<Stmt>) {
        let mut frames = self
            .sources
            .values()
            .flat_map(|s| &s.sites)
            .filter_map(|s| s.queue.as_ref())
            .filter(|q| {
                q.job.is_some()
                    && q.array
                        .strip_prefix("flow.")
                        .and_then(|n| n.parse::<usize>().ok())
                        .is_some_and(|n| n > start)
            })
            .collect::<Vec<_>>();
        frames.sort_by_key(|q| &q.array);
        frames.dedup_by_key(|q| &q.array);
        out.extend(frames.into_iter().map(|q| q.cancel()));
    }
    fn contains(&self, n: &str) -> bool {
        self.sources.contains_key(n)
            || self.views.contains_key(n)
            || self.handles.contains_key(n)
            || self.moved.contains(n)
    }
    fn view(&self, n: &str) -> Option<Pipeline> {
        self.views.get(n).cloned().or_else(|| {
            self.sources.contains_key(n).then(|| Pipeline {
                source: n.into(),
                inputs: vec![("0".into(), n.into())],
                latest: false,
                timing: None,
                batch: None,
                ops: vec![],
            })
        })
    }
}
impl Lower<'_> {
    pub(super) fn flag(&mut self, out: &mut Vec<Stmt>, init: Expr) -> String {
        let key = self.fresh();
        out.push(bind(key.clone(), init, None));
        key
    }
}
#[derive(Clone)]
struct Timing {
    pending: Option<String>,
    ns: i64,
    deadline: String,
    value: String,
}
