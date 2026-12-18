//! 意味解析（プリミティブ: `double` / `int` / `boolean` / `string`）。

use std::collections::{HashMap, HashSet};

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
    di.ownership = Default::default();
    super::flow::lower(di)?;
    super::parallel::lower(di)?;
    for class in di.classes.values_mut() {
        if class.kind == DeclKind::Namespace
            || !class.type_params.is_empty()
            || super::decorators::is_decorator_definition_class(class)
        {
            continue;
        }
        for i in 0..class.methods.len() {
            if class.methods[i].type_params.is_empty() {
                specialize::prepare(&mut class.methods[i], &mut di.structs)
                    .map_err(|d| d.located(class, class.methods[i].span))?;
            }
        }
    }
    // Materialize signature types before checking callers, independently of
    // class order or the presence of a matching construction in a body.
    let mut concrete = HashMap::new();
    for class in di.classes.values().filter(|c| c.type_params.is_empty()) {
        for method in &class.methods {
            if !method.type_params.is_empty()
                || crate::sem::applied::is_expression_factory(di, &class.name, method)
            {
                continue;
            }
            for ty in method
                .params
                .iter()
                .map(|p| &p.type_name)
                .chain(&method.return_type_name)
            {
                let Some((name, args)) = super::types::split_angle_type(ty) else {
                    continue;
                };
                if let Some(decl) = di.structs.get(&name) {
                    super::generics::ensure_monomorph_in_map(
                        &mut concrete,
                        &di.structs,
                        decl,
                        &args,
                    )
                    .map_err(|d| d.located(class, method.span))?;
                }
            }
        }
    }
    di.structs.extend(concrete);
    let mut class_names: Vec<String> = di
        .classes
        .keys()
        .filter(|name| {
            **name != MAP_BUILTIN && **name != LIST_BUILTIN && **name != PG_CONNECTION_BUILTIN
        })
        .cloned()
        .collect();
    class_names.sort();
    let mut pending = std::collections::VecDeque::new();
    let mut rewrites = Vec::new();
    for class_name in class_names {
        let class = di
            .classes
            .get(&class_name)
            .expect("class name from keys")
            .clone();
        if class.kind == DeclKind::Namespace {
            // Namespace constructors and their bodies were checked at resolution.
            continue;
        }
        if crate::sem::decorators::is_decorator_definition_class(&class) {
            continue;
        }
        if class.kind == DeclKind::Object && class.type_params.is_empty() {
            crate::sem::object::validate_object(di, &class)?;
        }
        for method in class.methods.iter() {
            let where_at = format!(
                "class {}.{}()",
                class.name,
                super::overload::source_name(&method.name)
            );
            // Generic objects are not runtime values. A factory's body is checked
            // at the call, where the type arguments are known.
            if class.kind == DeclKind::Object && !class.type_params.is_empty() {
                continue;
            }
            if crate::sem::applied::is_expression_factory(di, &class.name, method) {
                if let Some(hooks) = di
                    .decorator_artifacts
                    .method_hooks
                    .get(&(class.name.clone(), method.name.clone()))
                {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: 実行時に呼び出されない式ファクトリには Interceptor を適用できません"
                    )).located(&class, hooks.first().and_then(|hook| hook.span)));
                }
                continue;
            }
            if !method.type_params.is_empty() {
                specialize::validate(di, &class, method)
                    .map_err(|d| d.located(&class, method.span))?;
                continue;
            }
            let uses = check_method(di, &class, method, &where_at)?;
            for (span, key) in uses.calls() {
                pending.push_back((
                    key.clone(),
                    Vec::<Instance>::new(),
                    Diagnostic::new("").located(&class, Some(span)),
                ));
            }
            rewrites.push((class_name.clone(), method.name.clone(), uses));
        }
    }
    // Keep the original templates visible throughout inference. Only replace
    // call targets after all concrete declarations have passed normal checking.
    let generated = check_instances(di, pending)?;
    for (owner, name, uses) in rewrites {
        let method = di
            .classes
            .get_mut(&owner)
            .unwrap()
            .methods
            .iter_mut()
            .find(|m| m.name == name)
            .unwrap();
        uses.apply(method);
    }
    for (owner, method) in generated {
        di.classes.get_mut(&owner).unwrap().methods.push(method);
    }
    let artifacts = &di.decorator_artifacts;
    let mut hooks = artifacts
        .entries
        .iter()
        .map(|(key, layers)| (key, layers, true))
        .chain(
            artifacts
                .method_hooks
                .iter()
                .map(|(key, layers)| (key, layers, false)),
        )
        .collect::<Vec<_>>();
    hooks.sort_by_key(|(key, _, _)| *key);
    for ((class, method), layers, entry) in hooks {
        let template = !entry
            && di.classes[class]
                .methods
                .iter()
                .any(|m| m.name == *method && !m.type_params.is_empty());
        // The HTTP call checks the handler signature. A helper called "handle"
        // that is never passed to Http.serve is not a dispatch boundary.
        if entry
            && method == crate::HTTP_HANDLE_METHOD
            && !di.decorator_artifacts.http_handlers.contains(class)
        {
            return Err(Diagnostic::new(format!(
                "{class}.{method}: 手書きの handle は Http.serve の入口に限ります"
            ))
            .located(
                &di.classes[class],
                layers.first().and_then(|layer| layer.span),
            ));
        }
        let mut mappings = HashSet::new();
        for layer in layers {
            let diagnostic =
                |message: String| Diagnostic::new(message).located(&di.classes[class], layer.span);
            for (hook, ty) in &layer.typed_errors {
                if ty != "Error"
                    && !di
                        .structs
                        .get(ty)
                        .is_some_and(|s| !s.is_enum() && s.type_params.is_empty())
                {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): error の引数 {ty} は具体的な struct または Error です"
                    )));
                }
                if !mappings.insert((layer.method_level, ty)) {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): 同じ階層の error({ty}) が重複しています"
                    )));
                }
                // Only the return type depends on the specialization.
                if template {
                    continue;
                }
                let http =
                    class != &di.entry_class || !di.decorator_artifacts.http_handlers.is_empty();
                let expected = if !entry {
                    crate::method_return_type(di, class, method)?
                } else if http {
                    ValType::Struct(crate::HTTP_RESPONSE_STRUCT.into())
                } else {
                    ValType::Double
                };
                let actual = crate::method_return_type(di, &layer.provider, hook)?;
                if actual != expected {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): {}.error({ty}) の戻り型は {} が必要です（指定 {}）",
                        layer.provider,
                        super::types::format_val_type(&expected),
                        super::types::format_val_type(&actual)
                    )));
                }
            }
            for call in layer.before.iter().chain(&layer.after).chain(&layer.error) {
                let Expr::MethodCall { method: hook, .. } = call else {
                    unreachable!()
                };
                let ty = crate::method_return_type(di, &layer.provider, hook)?;
                if !matches!(ty, ValType::Void | ValType::Double) {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): {}.{hook} は void / double を返してください",
                        layer.provider
                    )));
                }
            }
        }
    }
    entry_run_return_type(di)?;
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
    super::effects::check(di)
}

type Pending = std::collections::VecDeque<(Instance, Vec<Instance>, Diagnostic)>;

fn check_instances(
    di: &mut ResolvedDi,
    mut pending: Pending,
) -> Result<Vec<(String, MethodDecl)>, Diagnostic> {
    let mut edges: HashMap<Instance, Vec<(Instance, Diagnostic)>> = HashMap::new();
    let mut reached = HashSet::new();
    let mut generated = Vec::new();
    while let Some((key, mut path, site)) = pending.pop_front() {
        if path.iter().any(|ancestor| {
            ancestor.owner == key.owner && ancestor.method == key.method && ancestor != &key
        }) {
            path.push(key);
            return Err(Diagnostic {
                message: format!(
                    "型引数を変更する再帰はできません: {}",
                    path.iter()
                        .map(Instance::label)
                        .collect::<Vec<_>>()
                        .join(" → ")
                ),
                ..site
            });
        }
        // Two entry points may reach the same concrete method. Reuse its
        // checked edges but test recursion for each newly reachable ancestor.
        let mut new_path = false;
        for ancestor in &path {
            new_path |= reached.insert((ancestor.clone(), key.clone()));
        }
        if let Some(calls) = edges.get(&key) {
            if !new_path || path.contains(&key) {
                continue;
            }
            path.push(key);
            for (next, site) in calls {
                pending.push_back((next.clone(), path.clone(), site.clone()));
            }
            continue;
        }
        let class = di.classes[&key.owner].clone();
        let mut method = key.instantiate(di).map_err(|d| Diagnostic {
            message: format!("{}: {}", key.label(), d.message),
            ..site.clone()
        })?;
        if let Some(hooks) = di
            .decorator_artifacts
            .method_hooks
            .get(&(class.name.clone(), key.method.clone()))
            .cloned()
        {
            di.decorator_artifacts
                .method_hooks
                .insert((class.name.clone(), method.name.clone()), hooks);
        }
        let uses = check_method(di, &class, &method, &key.label()).map_err(|mut d| {
            let location = site
                .file
                .as_ref()
                .map(|f| f.display().to_string())
                .unwrap_or_default();
            d.message = format!(
                "{} — {} の呼び出し元 {}:{}:{}",
                d.message,
                key.label(),
                location,
                site.line.unwrap_or(0),
                site.column.unwrap_or(0)
            );
            d
        })?;
        path.push(key.clone());
        let mut calls = Vec::new();
        for (span, next) in uses.calls() {
            let site = Diagnostic::new("").located(&class, Some(span));
            pending.push_back((next.clone(), path.clone(), site.clone()));
            calls.push((next.clone(), site));
        }
        edges.insert(key, calls);
        uses.apply(&mut method);
        generated.push((class.name, method));
    }
    Ok(generated)
}

fn check_method(
    di: &mut ResolvedDi,
    class: &ClassDecl,
    method: &MethodDecl,
    where_at: &str,
) -> Result<Uses, Diagnostic> {
    let mut uses = Uses::default();
    let param_types = method_param_types(di, method).map_err(|d| d.located(class, method.span))?;
    let mut projection_structs = HashMap::new();
    let falls_through;
    {
        let mut extents = super::array::Extents::default();
        for (name, ty) in &param_types {
            extents.bind(name, ty, None);
        }
        let live = std::cell::OnceCell::new();
        let mut ctx = MethodCheck {
            body: &method.body,
            live: &live,
            uses: &mut uses,
            extents,
            class,
            di,
            params: method_param_set(method),
            param_types,
            locals: HashSet::new(),
            local_types: HashMap::new(),
            ownership: Ownership::default(),
            in_callback: false,
            projection_structs: &mut projection_structs,
        };
        falls_through = check_block(&mut ctx, &method.body, where_at)?.is_some();
    }
    for name in ["DecimalError", "BoundsError"] {
        if projection_structs.contains_key(name) {
            di.decorator_artifacts.errors.insert(name.into());
        }
    }
    di.decorator_artifacts.allocation_errors |= uses.allocation_errors;
    di.structs.extend(projection_structs);
    let result =
        infer_method_return(di, class, method).map_err(|d| d.located(class, method.span))?;
    if falls_through && result != ValType::Void {
        return Err(err(where_at, "全ての経路で return または throw が必要です")
            .located(class, method.span));
    }
    let forward_local = match method.body.stmts.as_slice() {
        [
            ..,
            Stmt::Let {
                name,
                init:
                    Some(
                        Expr::New { .. }
                        | Expr::MethodCall { .. }
                        | Expr::StructLit { .. }
                        | Expr::ArrayLit { .. },
                    ),
                ..
            },
            Stmt::Return(Expr::Variable { name: returned, .. }),
        ] if name == returned => Some(name.clone()),
        _ => None,
    };
    di.ownership.methods.insert(
        (class.name.clone(), method.name.clone()),
        crate::ownership::MethodPlan {
            result,
            forward_local,
        },
    );
    Ok(uses)
}

struct MethodCheck<'a> {
    body: &'a Block,
    live: &'a std::cell::OnceCell<super::liveness::Liveness>,
    uses: &'a mut Uses,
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
        if matches!(stmt,Stmt::Expr(Expr::Call{callee,..}) if callee=="#resume:boundary" || callee=="#resume:wait" || callee=="#resume:pause" || callee=="#resume:yield")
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

fn check_stmt(ctx: &mut MethodCheck<'_>, stmt: &Stmt, where_at: &str) -> Result<Flow, Diagnostic> {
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
            if super::ffi::restricted(&ty)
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
            if super::ffi::borrowed(&ty)
                || matches!(
                    ty,
                    ValType::Slice(_) | ValType::View(_) | ValType::Ref(_) | ValType::MutRef(_)
                )
            {
                let mut types = MethodTypes {
                    uses: None,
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
                    && super::types::private_field_type(ctx.class, field) != Some("int")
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
            if super::ffi::restricted(&ty) {
                return Err(err(where_at, "外部資源・C の借用を return できません"));
            }
            if matches!(ty, ValType::Ref(_) | ValType::MutRef(_)) {
                let mut types = MethodTypes {
                    uses: None,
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
                Some(s) if super::ffi::slot(s).is_some() => {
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
                        super::ffi::slot(s).unwrap().into(),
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
            let bindings = super::enums::patterns(ctx.di, &ty, arms)?;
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
    if !super::types::is_condition_type(&check_expr(ctx, expr, at)?) {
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
        extents: &ctx.extents,
        class: ctx.class,
        di: ctx.di,
        extra_structs: ctx.projection_structs,
        params: ctx.param_types.clone(),
        locals: ctx.local_types.clone(),
    };
    ctx.ownership.check_access(expr, &mut types)?;
    ctx.ownership.check_uses(expr, &mut types, where_at)?;
    if let Expr::Assign { name, value } = expr {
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
        let vt = infer_expr(&mut types, value, where_at)?;
        if ctx.local_types.get(name) != Some(&vt) {
            return Err(err(
                where_at,
                format!("変数 {name} への代入の型が一致しません"),
            ));
        }
        return Ok(vt);
    }
    infer_expr(&mut types, expr, where_at)
}

fn err(where_at: &str, message: impl Into<String>) -> Diagnostic {
    Diagnostic::new(format!("{}: {}", where_at, message.into()))
}
