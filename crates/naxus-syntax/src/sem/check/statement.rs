use super::*;

pub(super) fn check_stmt(
    ctx: &mut MethodCheck<'_>,
    stmt: &Stmt,
    where_at: &str,
) -> Result<Flow, Diagnostic> {
    match stmt {
        Stmt::Let {
            name,
            type_ann,
            init,
        } => {
            if name == "this" {
                return Err(err(where_at, "this は let で宣言できません"));
            }
            if ctx.params.contains(name) || ctx.locals.contains(name) {
                return Err(err(
                    where_at,
                    format!("変数 {name} はすでに宣言されています"),
                ));
            }
            let resolved_ann = if let Some(tr) = type_ann {
                Some(
                    crate::sem::types::resolve_type_ref(ctx.di, tr)
                        .map_err(|d| err(where_at, d.message))?,
                )
            } else {
                None
            };
            let inferred = init
                .as_ref()
                .filter(|e| {
                    !(matches!(resolved_ann, Some(ValType::Ptr(_))) && matches!(e, Expr::Null))
                })
                .map(|e| check_expr(ctx, e, where_at))
                .transpose()?;
            if let Some(root) = init.as_ref().and_then(|e| borrowed_chain(ctx, e)) {
                return Err(err(
                    where_at,
                    format!(
                        "メソッドチェーンの結果は {root} の借用です。let に束縛せず {root} を使ってください"
                    ),
                ));
            }
            let ty = if let Some(ann) = resolved_ann {
                if let Some(got) = inferred {
                    if !crate::sem::types::val_types_assignable(ctx.di, &ann, &got) {
                        return Err(err(
                            where_at,
                            format!(
                                "型注釈 {} と式の型 {} が一致しません",
                                crate::sem::types::format_val_type(&ann),
                                crate::sem::types::format_val_type(&got)
                            ),
                        ));
                    }
                }
                ann
            } else {
                inferred.unwrap_or(ValType::Double)
            };
            if crate::sem::ffi::restricted(&ty)
                && !matches!(init,Some(Expr::Call{callee,..}) if ctx.di.extern_fns.get(callee).is_some_and(|f|f.c_abi))
            {
                return Err(err(
                    where_at,
                    "C の資源と借用は取得関数から直接初期化してください",
                ));
            }
            if init.is_none() && matches!(ty, ValType::Tag(_)) {
                return Err(err(where_at, "enum には初期値が必要です"));
            }
            if crate::sem::ffi::borrowed(&ty)
                || matches!(
                    ty,
                    ValType::Slice(_) | ValType::View(_) | ValType::Ref(_) | ValType::MutRef(_)
                )
            {
                let mut types = MethodTypes {
                    uses: None,
                    calls: None,
                    extents: &ctx.extents,
                    class: ctx.class,
                    di: ctx.di,
                    extra_structs: ctx.projection_structs,
                    params: ctx.param_types.clone(),
                    locals: ctx.local_types.clone(),
                };
                ctx.ownership
                    .keep_reference(name, init.as_ref(), &mut types, &ty)?;
            }
            if matches!(ty, ValType::Ptr(_)) && init.is_none() {
                return Err(err(where_at, "Ptr の初期化が必要です"));
            }
            if let Some(Expr::New {
                region: Some((owner, _)),
                ..
            }) = init
            {
                if !matches!(ctx.local_types.get(&scope_binding_key(owner)), Some(ValType::ClassInstance(s)) if s.starts_with("#arena") || s=="#frame" || s=="#fixed")
                {
                    return Err(err(where_at, "Arena の有効範囲外です"));
                }
                if !matches!(
                    ty,
                    ValType::ListInstance { .. } | ValType::MapInstance { .. } | ValType::Object(_)
                ) {
                    return Err(err(
                        where_at,
                        "Arena.object には実行時の object 型が必要です",
                    ));
                }
                ctx.ownership.pin_region(name);
            }
            ctx.ownership.bind(
                name,
                &ty,
                init.as_ref(),
                &ctx.extents,
                &ctx.params,
                where_at,
            )?;
            ctx.locals.insert(name.clone());
            ctx.extents.bind(name, &ty, init.as_ref());
            ctx.local_types.insert(name.clone(), ty);
        }
        Stmt::Throw(expr) => {
            let ty = check_expr(ctx, expr, where_at)?;
            let ValType::Struct(name) = ty else {
                return Err(err(where_at, "throw には所有可能な struct が必要です"));
            };
            if !matches!(expr, Expr::New { .. }) || !ctx.di.structs.contains_key(&name) {
                return Err(err(
                    where_at,
                    "throw new には具体的な struct を指定してください",
                ));
            }
            ctx.di.decorator_artifacts.errors.insert(name);
            return Ok(Flow::Returns);
        }
        Stmt::Return(expr) => {
            if ctx.in_callback {
                return Err(err(
                    where_at,
                    "withScope コールバック内では return できません",
                ));
            }
            // A private double is copied, unlike a borrowed ctor dependency.
            if let Expr::Field { object, field } = expr {
                let field_ty = if matches!(object.as_ref(), Expr::This)
                    && crate::sem::object::is_runtime_object(ctx.di, ctx.class)
                {
                    Some(crate::sem::object::object_field_type(
                        ctx.di, ctx.class, field,
                    )?)
                } else {
                    None
                };
                if let Some(ValType::NativeHandle(tag)) = &field_ty {
                    return Err(err(
                        where_at,
                        format!(
                            "this.{field} の NativeHandle<{tag}> は所有者から取り出して return できません"
                        ),
                    ));
                }
                let copied = matches!(
                    field_ty,
                    Some(
                        ValType::Double
                            | ValType::Int
                            | ValType::Number(_)
                            | ValType::Bool
                            | ValType::Decimal
                            | ValType::String
                    )
                );
                if matches!(object.as_ref(), Expr::This)
                    && !copied
                    && !is_private_double(ctx.class, field)
                    && crate::sem::types::private_field_type(ctx.class, field) != Some("int")
                {
                    return Err(err(
                        where_at,
                        format!(
                            "インスタンスフィールド `this.{field}` を return できません（DI 注入オブジェクトはインスタンスが所有）"
                        ),
                    ));
                }
            }
            let ty = check_expr(ctx, expr, where_at)?;
            if crate::sem::ffi::restricted(&ty) {
                return Err(err(where_at, "外部資源・C の借用を return できません"));
            }
            if matches!(ty, ValType::Ref(_) | ValType::MutRef(_)) {
                let mut types = MethodTypes {
                    uses: None,
                    calls: None,
                    extents: &ctx.extents,
                    class: ctx.class,
                    di: ctx.di,
                    extra_structs: ctx.projection_structs,
                    params: ctx.param_types.clone(),
                    locals: ctx.local_types.clone(),
                };
                ctx.ownership.return_reference(expr, &mut types, &ty)?;
            }
            if matches!(expr, Expr::This)
                && crate::sem::object::is_runtime_object(ctx.di, ctx.class)
            {
                return Ok(Flow::Returns); // チェーン: 受け手を借用のまま返す。
            }
            if let Some(root) = borrowed_chain(ctx, expr) {
                return Err(err(
                    where_at,
                    format!("メソッドチェーンの結果は {root} の借用のため return できません"),
                ));
            }
            ctx.ownership
                .check_return(expr, &ty, &ctx.params, where_at)?;
            return Ok(Flow::Returns);
        }
        Stmt::SetField { field, value }
            if crate::sem::object::is_runtime_object(ctx.di, ctx.class) =>
        {
            let expected = crate::sem::object::object_field_type(ctx.di, ctx.class, field)
                .map_err(|d| err(where_at, d.message))?;
            if !matches!(
                expected,
                ValType::Double
                    | ValType::Int
                    | ValType::Number(_)
                    | ValType::Bool
                    | ValType::Decimal
                    | ValType::String
            ) {
                return Err(err(
                    where_at,
                    format!(
                        "this.{field} は new で設定した後は置き換えられません（内部の状態はそのメソッドで変更してください）"
                    ),
                ));
            }
            if check_expr(ctx, value, where_at)? != expected {
                return Err(err(
                    where_at,
                    format!("this.{field} への代入の型が一致しません"),
                ));
            }
        }
        Stmt::SetField { field, value } => {
            let expected = match crate::sem::types::private_field_type(ctx.class, field) {
                Some("double") => ValType::Double,
                Some("int") => ValType::Int,
                Some("native") if matches!(value, Expr::Null) => return Ok(Flow::Continues),
                Some("native") => ValType::Native,
                Some(s) if crate::sem::ffi::slot(s).is_some() => {
                    if ctx.ownership.borrows_receiver() {
                        return Err(err(where_at, "借用中の C 資源は変更できません"));
                    }
                    if matches!(value, Expr::Null) {
                        return Ok(Flow::Continues);
                    }
                    if !matches!(value,Expr::Call{callee,..} if ctx.di.extern_fns.get(callee).is_some_and(|f|f.c_abi))
                    {
                        return Err(err(
                            where_at,
                            "NativeHandle は取得用 C 関数から直接初期化してください",
                        ));
                    }
                    ValType::Nullable(Box::new(ValType::NativeHandle(
                        crate::sem::ffi::slot(s).unwrap().into(),
                    )))
                }
                _ => {
                    return Err(err(
                        where_at,
                        format!(
                            "this.{field} への代入は private double / int / native フィールドのみです（コンストラクタ依存は変更できません）"
                        ),
                    ));
                }
            };
            if check_expr(ctx, value, where_at)? != expected {
                return Err(err(
                    where_at,
                    format!("this.{field} への代入には {expected:?} の値が必要です"),
                ));
            }
        }
        Stmt::WithScope {
            field,
            scope,
            binding,
            body,
        } => {
            if !scope.starts_with('#')
                && (!ctx
                    .class
                    .ctor_params
                    .iter()
                    .any(|p| p.name == *field && p.type_name == "AppScope")
                    || ctx.class.instance_fields.iter().any(|f| f.name == *field))
            {
                return Err(err(
                    where_at,
                    format!("this.{field}.withScope の受け手には AppScope を注入してください"),
                ));
            }
            if scope.starts_with('#') {
                if scope == "#frame"
                    && !matches!(ctx.local_types.get(&scope_binding_key(field)),Some(ValType::ClassInstance(parent)) if parent=="#arena"||parent=="#frame")
                {
                    return Err(err(
                        where_at,
                        "withFrame には拡張可能な標準 Arena が必要です",
                    ));
                }
                ctx.di.decorator_artifacts.regions = true;
                if let Some(provider) = scope.strip_prefix("#arena:") {
                    ctx.di
                        .decorator_artifacts
                        .region_factories
                        .insert(provider.into());
                }
                if let Some(row) = scope.strip_prefix("#pool:") {
                    if !ctx
                        .di
                        .structs
                        .get(row)
                        .is_some_and(|s| !s.is_enum() && s.type_params.is_empty())
                    {
                        return Err(err(where_at, "Pool には具体的な struct が必要です"));
                    }
                    ctx.di.decorator_artifacts.pool_rows.insert(row.into());
                }
            } else if !ctx.di.classes.contains_key(scope)
                || matches!(
                    scope.as_str(),
                    MAP_BUILTIN | LIST_BUILTIN | PG_CONNECTION_BUILTIN
                )
            {
                return Err(err(
                    where_at,
                    format!("withScope: スコープの class `{scope}` がありません"),
                ));
            }
            if ctx.params.contains(binding) || ctx.locals.contains(binding) {
                return Err(err(
                    where_at,
                    format!("スコープ引数 `{binding}` は宣言済みの変数と同名です"),
                ));
            }
            let mut child = ctx.child();
            child.in_callback = true;
            child.locals.insert(binding.clone());
            child.local_types.insert(
                scope_binding_key(binding),
                ValType::ClassInstance(scope.clone()),
            );
            // withScope は同期的に一度だけ実行される。
            if let Some(moved) = check_block(&mut child, body, where_at)? {
                ctx.ownership.moved = moved;
            }
        }
        Stmt::Expr(expr) => {
            check_expr(ctx, expr, where_at)?;
        }
        Stmt::Match { subject, arms } => {
            let ty = check_expr(ctx, subject, where_at)?;
            let bindings = crate::sem::enums::patterns(ctx.di, &ty, arms)?;
            let mut paths = Vec::new();
            for (arm, binding) in arms.iter().zip(bindings) {
                let mut branch = ctx.child();
                if let Some((name, ty)) = &binding {
                    if branch.params.contains(name) || !branch.locals.insert(name.clone()) {
                        return Err(
                            err(where_at, format!("変数 {name} はすでに宣言されています"))
                                .at(arm.span),
                        );
                    }
                    branch.local_types.insert(name.clone(), ty.clone());
                }
                if matches!(ty, ValType::Struct(_)) {
                    branch
                        .ownership
                        .match_subject(subject, binding.as_ref().map(|(n, _)| n.as_str()));
                }
                paths.push(check_block(&mut branch, &arm.body, where_at)?);
            }
            return Ok(merge_paths(ctx, paths));
        }
        Stmt::If {
            cond,
            then_branch,
            else_branch,
        } => {
            check_condition(ctx, cond, where_at)?;
            let narrowed = null_checked_local(cond).and_then(|name| {
                match ctx.local_types.get(&name).cloned() {
                    Some(ValType::Nullable(inner)) => Some((name, *inner)),
                    _ => None,
                }
            });
            let then_moves = check_block(ctx, then_branch, where_at)?;
            let saved_nullable = narrowed
                .as_ref()
                .and_then(|(name, _)| ctx.local_types.get(name).cloned());
            if let Some((name, inner)) = &narrowed {
                ctx.local_types.insert(name.clone(), inner.clone());
            }
            let else_moves = match else_branch {
                Some(eb) => check_block(ctx, eb, where_at)?,
                None => Some(ctx.ownership.moved.clone()),
            };
            if then_moves.is_none() {
                if let Some((name, inner)) = narrowed {
                    ctx.local_types.insert(name, inner);
                }
            } else if let Some((name, _)) = narrowed {
                if let Some(saved) = saved_nullable {
                    ctx.local_types.insert(name, saved);
                }
            }
            return Ok(merge_paths(ctx, [then_moves, else_moves]));
        }
        Stmt::For {
            init,
            cond,
            step,
            body,
        } => {
            let mut loop_ctx = ctx.child();
            if let Some(init) = init {
                check_stmt(&mut loop_ctx, init, where_at)?;
            }
            if let Some(c) = cond {
                check_condition(&mut loop_ctx, c, where_at)?;
            }
            if let Some(moved) = check_block(&mut loop_ctx, body, where_at)? {
                // 反復のたびに宣言し直されない所有元は、次の反復でも必要。
                if let Some(name) = moved.difference(&loop_ctx.ownership.moved).min() {
                    return Err(err(
                        where_at,
                        format!(
                            "ループ外で宣言した変数 `{name}` の所有権をループ内で移動できません"
                        ),
                    ));
                }
            }
            if let Some(s) = step {
                check_expr(&mut loop_ctx, s, where_at)?;
            }
            // 初期化式だけは反復しない。初期化で宣言した変数はここで破棄する。
            ctx.ownership.moved = loop_ctx.ownership.moved;
        }
        Stmt::Block(b) => {
            let Some(moved) = check_block(ctx, b, where_at)? else {
                return Ok(Flow::Returns);
            };
            ctx.ownership.moved = moved;
        }
    }
    Ok(Flow::Continues)
}

/// `if (name == null)` の `name`。null 側で return したあとは中身の型として使う。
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

fn borrowed_chain(ctx: &mut MethodCheck<'_>, expr: &Expr) -> Option<String> {
    let mut types = MethodTypes {
        uses: Some(ctx.uses),
        calls: Some(ctx.calls),
        extents: &ctx.extents,
        class: ctx.class,
        di: ctx.di,
        extra_structs: ctx.projection_structs,
        params: ctx.param_types.clone(),
        locals: ctx.local_types.clone(),
    };
    crate::sem::object::borrowed_chain_root(&mut types, expr)
}

fn check_condition(ctx: &mut MethodCheck<'_>, expr: &Expr, at: &str) -> Result<(), Diagnostic> {
    if !crate::sem::types::is_condition_type(&check_expr(ctx, expr, at)?) {
        return Err(err(at, "条件式には数値または boolean が必要です"));
    }
    Ok(())
}

fn check_expr(
    ctx: &mut MethodCheck<'_>,
    expr: &Expr,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    let mut types = MethodTypes {
        uses: Some(ctx.uses),
        calls: Some(ctx.calls),
        extents: &ctx.extents,
        class: ctx.class,
        di: ctx.di,
        extra_structs: ctx.projection_structs,
        params: ctx.param_types.clone(),
        locals: ctx.local_types.clone(),
    };
    ctx.ownership.check_access(expr, &mut types)?;
    ctx.ownership.check_uses(expr, &mut types, where_at)?;
    if let Expr::Assign { name, .. } = expr {
        if name == "this" {
            return Err(err(where_at, "this への代入はできません"));
        }
        if ctx.params.contains(name) && !ctx.locals.contains(name) {
            return Err(err(where_at, "引数への代入はできません"));
        }
        if !ctx.locals.contains(name) {
            return Err(err(
                where_at,
                format!("代入先の変数がありません（先に let {name} = … で宣言してください）"),
            ));
        }
    }
    infer_expr(&mut types, expr, where_at)
}
