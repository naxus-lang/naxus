//! 意味解析（プリミティブ: `double` / `int` / `boolean` / `string`）。

mod hooks;
mod instances;
mod methods;
mod signatures;
mod statement;

use instances::check_instances;
use statement::check_stmt;

use std::collections::{HashMap, HashSet};

use super::overload::ResolvedCalls;
use super::specialize::{self, Instance, Uses};
use crate::ast::{Block, ClassDecl, DeclKind, Expr, MethodDecl, Stmt};
use crate::di::ResolvedDi;
use crate::diagnostic::Diagnostic;
use crate::sem::builtin::{LIST_BUILTIN, MAP_BUILTIN, PG_CONNECTION_BUILTIN};
use crate::sem::ownership::Ownership;
use crate::sem::types::{
    MethodTypes, ValType, entry_run_return_type, infer_expr, infer_method_return,
    is_private_double, method_param_types, scope_binding_key,
};

pub fn check(di: &mut ResolvedDi) -> Result<(), Diagnostic> {
    check_with_calls(di).map(drop)
}

pub(crate) fn check_with_calls(di: &mut ResolvedDi) -> Result<ResolvedCalls, Diagnostic> {
    let mut calls = ResolvedCalls::default();
    di.ownership = Default::default();
    super::async_flow::lower(di)?;
    super::parallel::lower(di)?;
    signatures::prepare(di)?;
    methods::check(di, &mut calls)?;
    hooks::validate(di)?;
    entry_run_return_type(di)?;
    check_layouts(di)?;
    super::effects::check(di)?;
    Ok(calls)
}

fn check_layouts(di: &mut ResolvedDi) -> Result<(), Diagnostic> {
    di.layouts = crate::layout::compute(di, crate::layout::TARGET).map_err(Diagnostic::new)?;
    for (name, decl) in &di.structs {
        if decl.type_params.is_empty() {
            di.ownership.layout(name, &di.structs, &di.classes);
        }
    }
    for row in &di.decorator_artifacts.pool_rows {
        if di.ownership.needs_drop(row) {
            return Err(Diagnostic::new(format!(
                "Pool<{row}> は所有資源を持つ要素を格納できません"
            )));
        }
    }
    Ok(())
}

struct MethodCheck<'a> {
    body: &'a Block,
    live: &'a std::cell::OnceCell<super::liveness::Liveness>,
    uses: &'a mut Uses,
    calls: &'a mut ResolvedCalls,
    class: &'a ClassDecl,
    di: &'a mut ResolvedDi,
    params: HashSet<String>,
    param_types: HashMap<String, ValType>,
    locals: HashSet<String>,
    local_types: HashMap<String, ValType>,
    ownership: Ownership,
    extents: super::array::Extents,
    in_callback: bool,
    projection_structs: &'a mut HashMap<String, crate::ast::StructDecl>,
}

fn method_param_set(method: &MethodDecl) -> HashSet<String> {
    let mut s = HashSet::new();
    s.insert("this".to_string());
    for p in &method.params {
        s.insert(p.name.clone());
    }
    s
}

enum Flow {
    Continues,
    Returns,
}

/// 戻り値はブロックを抜けた時点でムーブ済みの外側の変数。全経路が return なら None。
fn check_block(
    ctx: &mut MethodCheck<'_>,
    block: &Block,
    where_at: &str,
) -> Result<Option<HashSet<String>>, Diagnostic> {
    let mut child = ctx.child();
    let mut returns = false;
    for (index, stmt) in block.stmts.iter().enumerate() {
        if child.ownership.has_loans()
            && let Some(live) = child
                .live
                .get_or_init(|| super::liveness::Liveness::analyze(child.body))
                .before(stmt)
        {
            child.ownership.expire(live)
        }
        if let Stmt::Expr(Expr::Call { callee, .. }) = stmt
            && crate::resume::suspends(callee)
        {
            let live = child
                .live
                .get_or_init(|| super::liveness::Liveness::analyze(child.body))
                .before(stmt);
            for (name, t) in &child.local_types {
                if live.is_some_and(|s| s.contains(name))
                    && matches!(
                        t,
                        ValType::Ptr(_)
                            | ValType::NativeHandle(_)
                            | ValType::CStr
                            | ValType::CBytes
                            | ValType::CStrArray
                            | ValType::PgConnectionInstance
                            | ValType::View(_)
                            | ValType::Slice(_)
                            | ValType::Ref(_)
                            | ValType::MutRef(_)
                    )
                {
                    return Err(err(
                        where_at,
                        format!("中断をまたいで {name} の借用・外部資源を保持できません"),
                    )
                    .located(child.class, block.spans.get(index).copied()));
                }
            }
        }
        // return 後の到達不能な文も、従来どおり移動後参照などを診断する。
        if matches!(
            check_stmt(&mut child, stmt, where_at)
                .map_err(|d| d.located(child.class, block.spans.get(index).copied()))?,
            Flow::Returns
        ) {
            returns = true;
        }
        if let Stmt::Let { name, .. } = stmt
            && name.starts_with("lane.")
            && !matches!(
                child.local_types.get(name),
                Some(ValType::Int | ValType::Double | ValType::Bool)
            )
        {
            return Err(err(
                where_at,
                "可変長 Task の中断を含む本体ではローカルに int / double / boolean を指定してください",
            ));
        }
    }
    if returns {
        return Ok(None);
    }
    let mut moved = child.ownership.moved;
    moved.retain(|name| ctx.locals.contains(name));
    Ok(Some(moved))
}

impl MethodCheck<'_> {
    fn child(&mut self) -> MethodCheck<'_> {
        MethodCheck {
            body: self.body,
            live: self.live,
            uses: self.uses,
            calls: self.calls,
            class: self.class,
            di: self.di,
            params: self.params.clone(),
            param_types: self.param_types.clone(),
            locals: self.locals.clone(),
            local_types: self.local_types.clone(),
            ownership: self.ownership.clone(),
            extents: self.extents.clone(),
            in_callback: self.in_callback,
            projection_structs: self.projection_structs,
        }
    }
}

fn merge_paths(
    ctx: &mut MethodCheck<'_>,
    paths: impl IntoIterator<Item = Option<HashSet<String>>>,
) -> Flow {
    let mut continuing = paths.into_iter().flatten();
    let Some(mut moved) = continuing.next() else {
        return Flow::Returns;
    };
    for path in continuing {
        moved.extend(path);
    }
    moved.retain(|n| ctx.locals.contains(n));
    ctx.ownership.moved = moved;
    Flow::Continues
}

fn err(where_at: &str, message: impl Into<String>) -> Diagnostic {
    Diagnostic::new(format!("{}: {}", where_at, message.into()))
}
