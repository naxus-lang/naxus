//! 意味解析（プリミティブ: `double` / `int` / `boolean` / `string`）。

use std::collections::{HashMap, HashSet};

use crate::ast::{Block, ClassDecl, DeclKind, Expr, MethodDecl, Stmt};
use crate::di::ResolvedDi;
use crate::diagnostic::Diagnostic;
use crate::sem::builtin::{LIST_BUILTIN, MAP_BUILTIN, PG_CONNECTION_BUILTIN};
use crate::sem::ownership::Ownership;
use crate::sem::types::{
    MethodTypes, ValType, entry_run_return_type, infer_expr, infer_method_return,
    is_primitive_type, is_private_double, list_element_type_name, map_value_type_name,
    method_param_types, scope_binding_key, struct_field_val_type,
};

const ALLOWED_BINOPS: &[&str] = &["+", "-", "*", "/", "<", ">", "<=", ">=", "==", "!="];

pub fn check(di: &mut ResolvedDi) -> Result<(), Diagnostic> {
    let mut class_names: Vec<String> = di
        .classes
        .keys()
        .filter(|name| {
            **name != MAP_BUILTIN && **name != LIST_BUILTIN && **name != PG_CONNECTION_BUILTIN
        })
        .cloned()
        .collect();
    class_names.sort();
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
            let where_at = format!("class {}.{}()", class.name, method.name);
            // Generic objects are not runtime values. A factory's body is checked
            // at the call, where the type arguments are known.
            if (class.kind == DeclKind::Object && !class.type_params.is_empty())
                || crate::sem::applied::is_expression_factory(di, &class.name, method)
            {
                continue;
            }
            if !method.type_params.is_empty() {
                return Err(err(&where_at, "実行時のジェネリックメソッドには未対応です"));
            }
            let param_types =
                method_param_types(di, method).map_err(|d| d.located(&class, method.span))?;
            let mut projection_structs = HashMap::new();
            {
                let mut ctx = MethodCheck {
                    class: &class,
                    di,
                    params: method_param_set(method),
                    param_types,
                    locals: HashSet::new(),
                    local_types: HashMap::new(),
                    ownership: Ownership::default(),
                    in_callback: false,
                    projection_structs: &mut projection_structs,
                };
                check_block(&mut ctx, &method.body, &where_at)?;
            }
            di.structs.extend(projection_structs);
            infer_method_return(di, &class, method).map_err(|d| d.located(&class, method.span))?;
        }
    }
    for ((class, method), layers) in &di.decorator_artifacts.entries {
        // The HTTP call checks the handler signature. A helper called "handle"
        // that is never passed to Http.serve is not a dispatch boundary.
        if method == crate::HTTP_HANDLE_METHOD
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
            if let Some((hook, ty)) = &layer.typed_error {
                if !di.structs.get(ty).is_some_and(|s| s.type_params.is_empty()) {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): onError の引数 {ty} は具体的な struct です"
                    )));
                }
                if !mappings.insert((layer.method_level, ty)) {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): 同じ階層の onError({ty}) が重複しています"
                    )));
                }
                let http =
                    class != &di.entry_class || !di.decorator_artifacts.http_handlers.is_empty();
                let expected = if http {
                    ValType::Struct(crate::HTTP_RESPONSE_STRUCT.into())
                } else {
                    ValType::Double
                };
                if crate::method_return_type(di, &layer.provider, hook)? != expected {
                    return Err(diagnostic(format!(
                        "class {class}.{method}(): onError({ty}) の戻り型は {expected:?} です"
                    )));
                }
            }
            for call in layer
                .before
                .iter()
                .chain(&layer.after)
                .chain(&layer.on_error)
            {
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
    Ok(())
}

struct MethodCheck<'a> {
    class: &'a ClassDecl,
    di: &'a mut ResolvedDi,
    params: HashSet<String>,
    param_types: HashMap<String, ValType>,
    locals: HashSet<String>,
    local_types: HashMap<String, ValType>,
    ownership: Ownership,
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
        // return 後の到達不能な文も、従来どおり移動後参照などを診断する。
        if matches!(
            check_stmt(&mut child, stmt, where_at)
                .map_err(|d| d.located(child.class, block.spans.get(index).copied()))?,
            Flow::Returns
        ) {
            returns = true;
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
            class: self.class,
            di: self.di,
            params: self.params.clone(),
            param_types: self.param_types.clone(),
            locals: self.locals.clone(),
            local_types: self.local_types.clone(),
            ownership: self.ownership.clone(),
            in_callback: self.in_callback,
            projection_structs: self.projection_structs,
        }
    }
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
            ctx.ownership
                .bind(name, &ty, init.as_ref(), &ctx.params, where_at)?;
            ctx.locals.insert(name.clone());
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
                let copied = crate::sem::object::is_runtime_object(ctx.di, ctx.class)
                    && matches!(
                        crate::sem::object::object_field_type(ctx.di, ctx.class, field),
                        Ok(ValType::Double | ValType::Int | ValType::Bool | ValType::String)
                    );
                if matches!(object.as_ref(), Expr::This)
                    && !copied
                    && !is_private_double(ctx.class, field)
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
                ValType::Double | ValType::Int | ValType::Bool | ValType::String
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
                Some("native") if matches!(value, Expr::Null) => return Ok(Flow::Continues),
                Some("native") => ValType::Native,
                _ => {
                    return Err(err(
                        where_at,
                        format!(
                            "this.{field} への代入は private double / native フィールドのみです（コンストラクタ依存は変更できません）"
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
            if !ctx
                .class
                .ctor_params
                .iter()
                .any(|p| p.name == *field && p.type_name == "AppScope")
                || ctx.class.instance_fields.iter().any(|f| f.name == *field)
            {
                return Err(err(
                    where_at,
                    format!("this.{field}.withScope の受け手には AppScope を注入してください"),
                ));
            }
            if !ctx.di.classes.contains_key(scope)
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
        Stmt::If {
            cond,
            then_branch,
            else_branch,
        } => {
            check_expr(ctx, cond, where_at)?;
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
            ctx.ownership.moved = match (then_moves, else_moves) {
                (Some(mut a), Some(b)) => {
                    a.extend(b);
                    a
                }
                (Some(moved), None) | (None, Some(moved)) => moved,
                (None, None) => return Ok(Flow::Returns),
            };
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
                check_expr(&mut loop_ctx, c, where_at)?;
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
        class: ctx.class,
        di: ctx.di,
        extra_structs: ctx.projection_structs,
        params: ctx.param_types.clone(),
        locals: ctx.local_types.clone(),
    };
    crate::sem::object::borrowed_chain_root(&mut types, expr)
}

fn check_expr(
    ctx: &mut MethodCheck<'_>,
    expr: &Expr,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    let mut types = MethodTypes {
        class: ctx.class,
        di: ctx.di,
        extra_structs: ctx.projection_structs,
        params: ctx.param_types.clone(),
        locals: ctx.local_types.clone(),
    };
    ctx.ownership.check_uses(expr, &mut types, where_at)?;
    if let Expr::Binary { op, .. } = expr {
        if !ALLOWED_BINOPS.contains(&op.as_str()) {
            return Err(err(where_at, "未対応の二項演算子です"));
        }
    }
    if let Expr::MethodCall {
        receiver,
        method,
        type_args: _,
        args,
        span,
    } = expr
    {
        if let Expr::Variable { name, .. } = receiver.as_ref() {
            if name == "console"
                || name == "Http"
                || name == "Kv"
                || name == "Json"
                || name == PG_CONNECTION_BUILTIN
            {
                return infer_expr(&mut types, expr, where_at);
            }
            if matches!(
                ctx.local_types.get(name),
                Some(ValType::MapInstance { .. } | ValType::ListInstance { .. })
            ) || matches!(
                ctx.local_types
                    .get(name)
                    .or_else(|| ctx.param_types.get(name)),
                Some(ValType::PgConnectionInstance | ValType::Object(_))
            ) {
                return infer_expr(&mut types, expr, where_at);
            }
        }
        if matches!(
            receiver.as_ref(),
            Expr::MethodCall { .. } | Expr::New { .. }
        ) || crate::sem::object::is_runtime_object(ctx.di, ctx.class)
        {
            return infer_expr(&mut types, expr, where_at);
        }
        if let Expr::Field { object, field } = receiver.as_ref() {
            if let Expr::Variable { name, .. } = object.as_ref() {
                let struct_ty = ctx
                    .local_types
                    .get(name)
                    .or_else(|| ctx.param_types.get(name));
                if let Some(ValType::Struct(struct_name)) = struct_ty {
                    if let Ok(fty) = struct_field_val_type(ctx.di, struct_name, field) {
                        if list_element_type_name(&fty).is_some()
                            || map_value_type_name(&fty).is_some()
                        {
                            return infer_expr(&mut types, expr, where_at);
                        }
                    }
                }
            }
        }
        let (field_name, recv_class) = match receiver.as_ref() {
            Expr::This => (String::new(), ctx.class.name.clone()),
            Expr::Field { object, field } => {
                if !matches!(object.as_ref(), Expr::This) {
                    return Err(err(
                        where_at,
                        "メソッド呼び出しは this.フィールド.method() を想定しています",
                    ));
                }
                let fields: HashMap<_, _> = ctx
                    .class
                    .ctor_params
                    .iter()
                    .map(|p| (p.name.as_str(), p.type_name.as_str()))
                    .collect();
                let ty = *fields
                    .get(field.as_str())
                    .ok_or_else(|| err(where_at, format!("未知のフィールドです: {field}")))?;
                if is_primitive_type(ty) {
                    return Err(err(
                        where_at,
                        format!("this.{field} はクラス型ではないためメソッドを呼べません"),
                    ));
                }
                (field.clone(), ty.to_string())
            }
            _ => {
                return Err(err(
                    where_at,
                    "メソッド呼び出しのレシーバが不正です（this.フィールド.method() を想定）",
                ));
            }
        };
        let Some(m) = ctx
            .di
            .classes
            .get(&recv_class)
            .and_then(|c| c.methods.iter().find(|m| m.name == *method))
        else {
            return Err(span_diag(
                span,
                format!(
                    "class {recv_class} にメソッド {method} がありません（this.{field_name}.{method}）"
                ),
            ));
        };
        crate::sem::types::validate_method_arg_count(m, args.len())
            .map_err(|d| span_diag(span, format!("{recv_class}.{method}: {}", d.message)))?;
    }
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

fn span_diag(span: &Option<crate::ast::SourceSpan>, message: impl Into<String>) -> Diagnostic {
    let mut d = Diagnostic::new(message);
    if let Some(s) = span {
        d = d.at(*s);
    }
    d
}
