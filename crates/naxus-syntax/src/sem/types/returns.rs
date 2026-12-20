use super::arguments::method_param_set;
use super::resolve::resolve_method_return_type;
use super::{
    Block, ClassDecl, Diagnostic, Expr, HashMap, MethodDecl, MethodTypes, ResolvedDi, Stmt,
    StructDecl, ValType, format_val_type, infer_expr, resolve_type_ref, val_types_assignable,
};

pub fn method_return_type(
    di: &ResolvedDi,
    class_name: &str,
    method: &str,
) -> Result<ValType, Diagnostic> {
    let class = di
        .classes
        .get(class_name)
        .ok_or_else(|| Diagnostic::new(format!("クラスが見つかりません: {class_name}")))?;
    let m = class
        .methods
        .iter()
        .find(|m| m.name == method)
        .ok_or_else(|| {
            Diagnostic::new(format!(
                "class {class_name} にメソッド {method} がありません"
            ))
        })?;
    method_decl_return_type(di, class, m)
}

/// Generated declarations need not be present in the source class's method list.
pub fn method_decl_return_type(
    di: &ResolvedDi,
    class: &ClassDecl,
    m: &MethodDecl,
) -> Result<ValType, Diagnostic> {
    infer_callee_return(di, class, m, &mut HashMap::new())
}

// Keep concrete struct applications discovered while inferring a later
// declaration available to the caller (e.g. unbox(makeBox())).
pub(super) fn infer_callee_return(
    di: &ResolvedDi,
    class: &ClassDecl,
    m: &MethodDecl,
    extra_structs: &mut HashMap<String, StructDecl>,
) -> Result<ValType, Diagnostic> {
    let key = (class.name.clone(), m.name.clone());
    if let Some(plan) = di.ownership.methods.get(&key) {
        return Ok(plan.result.clone());
    }
    if let Some(rt) = &m.return_type_name {
        return resolve_method_return_type(di, rt);
    }
    // Only the current inference stack is active, never other LSP requests.
    thread_local! {static ACTIVE:std::cell::RefCell<std::collections::HashSet<(String,String)>>=Default::default();}
    if !ACTIVE.with(|a| a.borrow_mut().insert(key.clone())) {
        return Err(Diagnostic::new(format!(
            "再帰する {}.{} は戻り型を指定してください",
            class.name, m.name
        ))
        .located(class, m.span));
    }
    let result = infer_method_return_core(di, class, m, extra_structs, false);
    ACTIVE.with(|a| a.borrow_mut().remove(&key));
    result.map_err(|d| d.located(class, m.span))
}

pub fn entry_run_return_type(di: &mut ResolvedDi) -> Result<ValType, Diagnostic> {
    let ty = method_return_type(di, &di.entry_class, &di.entry_method)?;
    if !matches!(ty, ValType::Double | ValType::String) {
        return Err(Diagnostic::new(
            "App.run() の戻りは double または string である必要があります".to_string(),
        ));
    }
    Ok(ty)
}

pub fn infer_method_return(
    di: &mut ResolvedDi,
    class: &ClassDecl,
    method: &MethodDecl,
) -> Result<ValType, Diagnostic> {
    let mut extra_structs = HashMap::new();
    let ty = infer_method_return_core(di, class, method, &mut extra_structs, true)?;
    di.structs.extend(extra_structs);
    Ok(ty)
}

fn infer_method_return_core(
    di: &ResolvedDi,
    class: &ClassDecl,
    method: &MethodDecl,
    extra_structs: &mut HashMap<String, StructDecl>,
    check_runtime_result: bool,
) -> Result<ValType, Diagnostic> {
    let where_at = format!(
        "class {}.{}()",
        class.name,
        crate::sem::overload::source_name(&method.name)
    );
    let mut ctx = MethodTypes {
        uses: None,
        calls: None,
        extents: &Default::default(),
        class,
        di,
        extra_structs,
        params: method_param_set(di, method)?,
        locals: HashMap::new(),
    };
    if let Some(rt) = &method.return_type_name {
        let declared = resolve_method_return_type(di, rt)?;
        if matches!(declared, ValType::Void) {
            if !crate::sem::object::block_returns(&method.body).is_empty() {
                return Err(Diagnostic::new(format!(
                    "{where_at}: void メソッドに return は書けません"
                )));
            }
            return finish_method_return_ty(ValType::Void, check_runtime_result, &where_at);
        }
        for (i, stmt) in method.body.stmts.iter().enumerate() {
            if let Some(got) = return_type_from_stmt(&mut ctx, stmt, &where_at)
                .map_err(|d| d.located(class, method.body.spans.get(i).copied()))?
            {
                if !val_types_assignable(di, &declared, &got) {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: return の型 {got:?} は宣言 {declared:?} と一致しません"
                    )));
                }
            }
        }
        return finish_method_return_ty(declared, check_runtime_result, &where_at);
    }
    let mut found: Option<ValType> = None;
    for (i, stmt) in method.body.stmts.iter().enumerate() {
        if let Some(ty) = return_type_from_stmt(&mut ctx, stmt, &where_at)
            .map_err(|d| d.located(class, method.body.spans.get(i).copied()))?
        {
            match found {
                None => found = Some(ty),
                Some(ref prev) if prev == &ty => {}
                Some(prev) => {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: return の型が一致しません（{prev:?} と {ty:?}）"
                    )));
                }
            }
        }
    }
    let ty = found.ok_or_else(|| {
        Diagnostic::new(format!(
            "{where_at}: return がないか、return の型を決定できません"
        ))
    })?;
    finish_method_return_ty(ty, check_runtime_result, &where_at)
}

fn finish_method_return_ty(
    ty: ValType,
    check_runtime_result: bool,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if matches!(ty, ValType::View(_) | ValType::Ptr(_)) {
        return Err(Diagnostic::new("view・ポインタは返却できません"));
    }
    if matches!(ty, ValType::Slice(_)) {
        return Err(Diagnostic::new(format!(
            "{where_at}: 借用した Slice は返せません。Array を返してください"
        )));
    }
    if ty == ValType::PgConnectionInstance {
        return Err(Diagnostic::new("ローカル PgConnection は返せません"));
    }
    if ty == ValType::Error {
        return Err(Diagnostic::new(format!(
            "{where_at}: 借用した Error は返せません"
        )));
    }
    if matches!(&ty, ValType::Nullable(inner) if **inner != ValType::String) {
        return Err(Diagnostic::new(format!(
            "{where_at}: string 以外の nullable の戻り値は未対応です。null を判定してから返してください"
        )));
    }
    if check_runtime_result && matches!(ty, ValType::ClassInstance(_)) {
        return Err(Diagnostic::new(format!(
            "{where_at}: DI クラスは返せません"
        )));
    }
    Ok(ty)
}

pub(super) fn return_type_from_stmt(
    ctx: &mut MethodTypes<'_>,
    stmt: &Stmt,
    where_at: &str,
) -> Result<Option<ValType>, Diagnostic> {
    match stmt {
        Stmt::Match { subject, arms } => {
            let subject_ty = infer_expr(ctx, subject, where_at)?;
            let bindings = crate::sem::enums::patterns(ctx.di, &subject_ty, arms)?;
            let mut result = None;
            for (arm, binding) in arms.iter().zip(bindings) {
                let saved = ctx.locals.clone();
                if let Some((name, ty)) = binding {
                    ctx.locals.insert(name, ty);
                }
                if let Some(ty) = return_types_from_block(ctx, &arm.body, where_at)? {
                    result =
                        Some(merge_return_ty(where_at, result, ty).map_err(|d| d.at(arm.span))?);
                }
                ctx.locals = saved;
            }
            Ok(result)
        }
        Stmt::Throw(_) => Ok(None),
        Stmt::Return(expr) => Ok(Some(infer_expr(ctx, expr, where_at)?)),
        Stmt::Let {
            name,
            type_ann,
            init,
        } => {
            let ty = if let Some(tr) = type_ann {
                let ann = resolve_type_ref(ctx.di, tr)?;
                if let Some(init) = init
                    && !(matches!(ann, ValType::Ptr(_)) && matches!(init, Expr::Null))
                {
                    let got = infer_expr(ctx, init, where_at)?;
                    if !val_types_assignable(ctx.di, &ann, &got) {
                        return Err(Diagnostic::new(format!(
                            "{where_at}: 型注釈 {} と式の型 {} が一致しません",
                            format_val_type(&ann),
                            format_val_type(&got)
                        )));
                    }
                }
                ann
            } else if let Some(init) = init {
                infer_expr(ctx, init, where_at)?
            } else {
                ValType::Double
            };
            ctx.locals.insert(name.clone(), ty);
            Ok(None)
        }
        Stmt::If {
            cond,
            then_branch,
            else_branch,
        } => {
            let narrowed =
                null_checked_local(cond).and_then(|name| match ctx.locals.get(&name).cloned() {
                    Some(ValType::Nullable(inner)) => Some((name, *inner)),
                    _ => None,
                });
            let mut found = return_types_from_block(ctx, then_branch, where_at)?;
            let then_returns =
                found.is_some() || matches!(then_branch.stmts.last(), Some(Stmt::Throw(_)));
            let saved = narrowed
                .as_ref()
                .and_then(|(name, _)| ctx.locals.get(name).cloned());
            if let Some((name, inner)) = &narrowed {
                ctx.locals.insert(name.clone(), inner.clone());
            }
            if let Some(eb) = else_branch {
                if let Some(ty) = return_types_from_block(ctx, eb, where_at)? {
                    found = Some(merge_return_ty(where_at, found, ty)?);
                }
            }
            if !then_returns {
                if let Some((name, _)) = narrowed {
                    if let Some(saved) = saved {
                        ctx.locals.insert(name, saved);
                    }
                }
            }
            Ok(found)
        }
        Stmt::Block(b) => return_types_from_block(ctx, b, where_at),
        Stmt::For { init, body, .. } => {
            if let Some(init) = init {
                return_type_from_stmt(ctx, init, where_at)?;
            }
            return_types_from_block(ctx, body, where_at)
        }
        // A callback cannot return from its enclosing method or declare a local in it.
        Stmt::WithScope { .. } | Stmt::SetField { .. } | Stmt::Expr(_) => Ok(None),
    }
}

fn merge_return_ty(
    where_at: &str,
    found: Option<ValType>,
    ty: ValType,
) -> Result<ValType, Diagnostic> {
    match found {
        None => Ok(ty),
        Some(prev) if prev == ty => Ok(prev),
        Some(prev) => Err(Diagnostic::new(format!(
            "{where_at}: return の型が一致しません（{prev:?} と {ty:?}）"
        ))),
    }
}

fn null_checked_local(cond: &Expr) -> Option<String> {
    let Expr::Binary { op, left, right } = cond else {
        return None;
    };
    if op != "==" {
        return None;
    }
    match (left.as_ref(), right.as_ref()) {
        (Expr::Variable { name, .. }, Expr::Null) | (Expr::Null, Expr::Variable { name, .. }) => {
            Some(name.clone())
        }
        _ => None,
    }
}

fn return_types_from_block(
    ctx: &mut MethodTypes<'_>,
    block: &Block,
    where_at: &str,
) -> Result<Option<ValType>, Diagnostic> {
    let mut found: Option<ValType> = None;
    for stmt in &block.stmts {
        if let Some(ty) = return_type_from_stmt(ctx, stmt, where_at)? {
            match found {
                None => found = Some(ty),
                Some(ref prev) if prev == &ty => {}
                Some(prev) => {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: return の型が一致しません（{prev:?} と {ty:?}）"
                    )));
                }
            }
        }
    }
    Ok(found)
}
