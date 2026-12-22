use super::builtins::{
    infer_json_decode, infer_kv_builtin, infer_pg_connection_instance_method,
    infer_pg_connection_open,
};
use super::collections::{infer_list_instance_method, infer_map_instance_method};
use super::expression::unfinished_generic_object;
use super::fields::{field_type, struct_field_val_type_in_ctx};
use super::http::infer_http_builtin;
use super::returns::infer_callee_return;
use super::{
    Diagnostic, Expr, KV_BUILTIN, MethodTypes, PG_CONNECTION_BUILTIN, ValType, bound_scope, err,
    infer_expr, infer_receiver, is_primitive_type, list_element_type_name, map_value_type_name,
    span_diag, split_angle_type,
};

pub(super) fn infer_method_call(
    ctx: &mut MethodTypes<'_>,
    expr: &Expr,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    let Expr::MethodCall {
        receiver,
        method,
        type_args,
        args,
        span,
    } = expr
    else {
        unreachable!("method call dispatch")
    };
    if let Expr::Variable { name, .. } = receiver.as_ref()
        && let Some(row) = bound_scope(ctx, name)
            .and_then(|s| s.strip_prefix("#pool:"))
            .map(str::to_owned)
    {
        if args.len() != 1 || !type_args.is_empty() {
            return Err(span_diag(span, "Pool の操作には引数が 1 個必要です"));
        }
        let ty = infer_expr(ctx, &args[0], where_at)?;
        return match method.as_str() {
            "insert" if ty == ValType::Struct(row.clone()) => Ok(ValType::Int),
            "get" if ty == ValType::Int => Ok(ValType::Struct(row)),
            "has" | "remove" if ty == ValType::Int => Ok(ValType::Bool),
            _ => Err(span_diag(
                span,
                format!("Pool<{row}> の操作または引数の型が不正です"),
            )),
        };
    }
    if matches!(receiver.as_ref(),Expr::Variable{name,..} if name=="#layout") {
        crate::layout::query(ctx.di, ctx.extra_structs, method, type_args, args)
            .map_err(|e| span_diag(span, e))?;
        return Ok(ValType::Int);
    }
    let string_method = crate::sem::string::StringMethod::named(method);
    if (string_method.is_some() || method == "slice") && !matches!(receiver.as_ref(), Expr::This) {
        let ty = infer_receiver(ctx, receiver, where_at)?;
        let ty = match ty {
            ValType::Ref(t) | ValType::MutRef(t) => *t,
            other => other,
        };
        if matches!(ty, ValType::Array { .. } | ValType::Slice(_)) {
            if !type_args.is_empty() {
                return Err(span_diag(span, "配列操作に型引数は指定できません"));
            }
            return crate::sem::array::method(ctx, &ty, receiver, method, args, where_at);
        }
        if ty == ValType::String
            && let Some(op) = string_method
        {
            if !type_args.is_empty() {
                return Err(span_diag(
                    span,
                    format!("string.{method} に型引数は指定できません"),
                ));
            }
            return op
                .check(ctx, receiver, method, args, where_at)
                .map_err(|d| match span {
                    Some(s) if d.line.is_none() => d.at(*s),
                    _ => d,
                });
        }
    }
    if matches!(method.as_str(), "round" | "divide")
        && !matches!(receiver.as_ref(), Expr::This)
        && infer_receiver(ctx, receiver, where_at)? == ValType::Decimal
    {
        if !type_args.is_empty() {
            return Err(span_diag(span, "decimal の演算に型引数は指定できません"));
        }
        return crate::sem::decimal::method(ctx, method, args, where_at);
    }
    if method == "resolve" && !type_args.is_empty() && resolved_receiver(ctx, expr)?.is_some() {
        return Err(span_diag(
            span,
            "resolve<T>() の生の参照は値として使えません（直後にメソッドを呼んでください）",
        ));
    }
    if let Some(ty) = crate::sem::applied::try_infer(ctx, expr, where_at)? {
        return Ok(ty);
    }
    if let Expr::MethodCall { .. } = receiver.as_ref() {
        // Validate the complete generic chain with its literal name
        // binding before resolving any unbound receiver in isolation.
        if let Some(ty) =
            crate::sem::const_query::try_infer_const_query_return(ctx, expr, where_at)?
        {
            return Ok(ty);
        }
        let scoped = resolved_receiver(ctx, receiver)?;
        let recv_ty = match scoped {
            Some(class) => ValType::ClassInstance(class.to_owned()),
            None => infer_receiver(ctx, receiver, where_at)?,
        };
        if let Some(elem) = list_element_type_name(&recv_ty) {
            return infer_list_instance_method(ctx, method, args, span, where_at, &elem);
        }
        if let Some(vt) = map_value_type_name(&recv_ty) {
            return infer_map_instance_method(ctx, method, args, span, where_at, &vt);
        }
        if let ValType::Object(owner) = &recv_ty {
            return crate::sem::object::infer_object_call(ctx, owner, expr, where_at);
        }
        let ValType::ClassInstance(recv_class) = recv_ty else {
            return Err(span_diag(
                span,
                "メソッドチェインの受け手はクラスインスタンスである必要があります",
            ));
        };
        let recv = ctx
            .di
            .classes
            .get(&recv_class)
            .ok_or_else(|| err(where_at, format!("クラスが見つかりません: {recv_class}")))?;
        if let Some(result) = crate::sem::specialize::call(ctx, recv, expr, where_at)? {
            return Ok(result);
        }
        let m = crate::sem::overload::resolve_call(ctx, recv, method, args, span, where_at)?
            .ok_or_else(|| {
                span_diag(
                    span,
                    format!("class {recv_class} にメソッド {method} がありません"),
                )
            })?;
        if scoped.is_some() && !type_args.is_empty() {
            return Err(span_diag(
                span,
                "resolve したインスタンスのメソッドに型引数は付けられません",
            ));
        }

        let result = infer_callee_return(ctx.di, recv, m, ctx.extra_structs)?;
        if scoped.is_some() && matches!(result, ValType::ClassInstance(_) | ValType::Native) {
            return Err(span_diag(
                span,
                "resolve したインスタンスのメソッドから生の参照を取り出せません",
            ));
        }
        return Ok(result);
    }
    if let Expr::Variable { name, .. } = receiver.as_ref() {
        if bound_scope(ctx, name).is_some() {
            return Err(span_diag(
                span,
                format!(
                    "スコープ引数 `{name}` は `{name}.resolve<T>().method(...)` の形でのみ使えます"
                ),
            ));
        }
    }
    if let Expr::Variable { name, .. } = receiver.as_ref() {
        if name == KV_BUILTIN {
            return infer_kv_builtin(ctx, method, args, span, where_at);
        }
        if name == PG_CONNECTION_BUILTIN {
            if method == "open" {
                return infer_pg_connection_open(ctx, args, span, where_at);
            }
            return Err(span_diag(
                span,
                format!(
                    "PgConnection.{method} は未対応です。組み込みは PgConnection.open のみです（インスタンスは conn.scalar / conn.close）"
                ),
            ));
        }
        if name == "Json" && method == "encode" {
            if args.len() != 1 || !type_args.is_empty() {
                return Err(span_diag(span, "Json.encode(value) は引数 1 個です"));
            }
            let ty = infer_expr(ctx, &args[0], where_at)?;
            let name = match &ty {
                ValType::Struct(name)
                | ValType::ListInstance {
                    element_type: name, ..
                } => name,
                _ => {
                    return Err(span_diag(
                        span,
                        "Json.encode には struct または List<struct> が必要です",
                    ));
                }
            };
            let decl = ctx
                .extra_structs
                .get(name)
                .or_else(|| ctx.di.structs.get(name));
            if !decl.is_some_and(|s| {
                !s.is_enum()
                    && s.fields.iter().all(|f| {
                        !f.nullable
                            && matches!(
                                f.type_name.as_str(),
                                "int" | "double" | "boolean" | "string" | "decimal"
                            )
                    })
            }) {
                return Err(span_diag(
                    span,
                    "Json.encode には非 nullable の int / double / decimal / boolean / string だけを持つ struct を指定してください",
                ));
            }
            return Ok(ValType::String);
        }
        if name == "Json" && method == "decode" {
            return infer_json_decode(ctx, type_args, args, span, where_at);
        }
        if name == "Json" && method == "peekDecodeOk" {
            if !type_args.is_empty() || !args.is_empty() {
                return Err(span_diag(
                    span,
                    "Json.peekDecodeOk() に引数や型引数は付けられません",
                ));
            }
            return Ok(ValType::Bool);
        }
        if name == "Http" {
            return infer_http_builtin(ctx, method, args, span, where_at);
        }
    }
    if let Expr::Variable { name, .. } = receiver.as_ref() {
        if let Some(ValType::Struct(_)) = ctx.locals.get(name) {
            return Err(span_diag(
                span,
                format!("struct 変数 {name} にメソッドはありません（MVP）"),
            ));
        }
        if name == "console" {
            if method != "log" {
                return Err(span_diag(
                    span,
                    format!(
                        "console.{method} は未対応です。組み込みは console.log(...) のみです（import 不要）"
                    ),
                ));
            }
            if args.is_empty() {
                return Err(span_diag(span, "console.log には引数が 1 個以上必要です"));
            }
            for arg in args {
                match infer_expr(ctx, arg, where_at)? {
                    ValType::Double
                    | ValType::Int
                    | ValType::Number(_)
                    | ValType::String
                    | ValType::Decimal => {}
                    _ => {
                        return Err(span_diag(
                            span,
                            "console.log の引数は数値または string です",
                        ));
                    }
                }
            }
            return Ok(ValType::Double);
        }
        if let Some(ValType::MapInstance { value_type, .. }) =
            ctx.locals.get(name).or_else(|| ctx.params.get(name))
        {
            let value_type = value_type.clone();
            return infer_map_instance_method(ctx, method, args, span, where_at, &value_type);
        }
        if let Some(ValType::ListInstance { element_type, .. }) =
            ctx.locals.get(name).or_else(|| ctx.params.get(name))
        {
            let element_type = element_type.clone();
            return infer_list_instance_method(ctx, method, args, span, where_at, &element_type);
        }
        if ctx.locals.get(name) == Some(&ValType::PgConnectionInstance)
            || ctx.params.get(name) == Some(&ValType::PgConnectionInstance)
        {
            return infer_pg_connection_instance_method(ctx, method, args, span, where_at);
        }
        if let Some(ValType::Object(owner)) = ctx.locals.get(name).or_else(|| ctx.params.get(name))
        {
            let owner = owner.clone();
            return crate::sem::object::infer_object_call(ctx, &owner, expr, where_at);
        }
        return Err(err(where_at, format!("未定義の変数です: {name}")));
    }
    if let Expr::Field { object, field } = receiver.as_ref() {
        if !matches!(object.as_ref(), Expr::This | Expr::Variable { .. }) {
            let ty = infer_expr(ctx, receiver, where_at)?;
            if let Some(elem) = list_element_type_name(&ty) {
                return infer_list_instance_method(ctx, method, args, span, where_at, &elem);
            }
            if let Some(vt) = map_value_type_name(&ty) {
                return infer_map_instance_method(ctx, method, args, span, where_at, &vt);
            }
        }
        if let Expr::Variable { name, .. } = object.as_ref() {
            let struct_ty = ctx.locals.get(name).or_else(|| ctx.params.get(name));
            if let Some(ValType::Struct(struct_name)) = struct_ty {
                let fty = struct_field_val_type_in_ctx(ctx, struct_name, field)
                    .map_err(|d| err(where_at, d.message))?;
                if let Some(elem) = list_element_type_name(&fty) {
                    return infer_list_instance_method(ctx, method, args, span, where_at, &elem);
                }
                if let Some(vt) = map_value_type_name(&fty) {
                    return infer_map_instance_method(ctx, method, args, span, where_at, &vt);
                }
            }
        }
    }
    if let Expr::Field { object, field } = receiver.as_ref() {
        if matches!(object.as_ref(), Expr::This)
            && crate::sem::object::is_runtime_object(ctx.di, ctx.class)
        {
            let fty = crate::sem::object::object_field_type(ctx.di, ctx.class, field)
                .map_err(|d| err(where_at, d.message))?;
            if let Some(elem) = list_element_type_name(&fty) {
                return infer_list_instance_method(ctx, method, args, span, where_at, &elem);
            }
            if let Some(vt) = map_value_type_name(&fty) {
                return infer_map_instance_method(ctx, method, args, span, where_at, &vt);
            }
            if let ValType::Object(owner) = fty {
                return crate::sem::object::infer_object_call(ctx, &owner, expr, where_at);
            }
        }
    }
    if !matches!(receiver.as_ref(), Expr::This | Expr::Field { .. }) {
        if let ValType::Object(owner) = infer_receiver(ctx, receiver, where_at)? {
            return crate::sem::object::infer_object_call(ctx, &owner, expr, where_at);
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
            let ty = field_type(ctx.class, field)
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
                "メソッド呼び出しのレシーバが不正です（this または this.フィールド.method() を想定）",
            ));
        }
    };
    let recv = ctx
        .di
        .classes
        .get(&recv_class)
        .ok_or_else(|| err(where_at, format!("クラスが見つかりません: {recv_class}")))?;
    if let Some(result) = crate::sem::specialize::call(ctx, recv, expr, where_at)? {
        return Ok(result);
    }
    let m = crate::sem::overload::resolve_call(ctx, recv, method, args, span, where_at)?
        .ok_or_else(|| {
            let at = if field_name.is_empty() {
                format!("this.{method}")
            } else {
                format!("this.{field_name}.{method}")
            };
            span_diag(
                span,
                format!("class {recv_class} にメソッド {method} がありません（{at}）"),
            )
        })?;
    if crate::sem::applied::is_expression_factory(ctx.di, &recv_class, m) {
        let message = m
            .return_type_name
            .as_deref()
            .and_then(|ty| split_angle_type(ty))
            .and_then(|(base, _)| ctx.di.classes.get(&base))
            .and_then(|class| unfinished_generic_object(class))
            .unwrap_or_else(|| {
                "ジェネリック object は同じ式でメソッドを呼んでください".to_string()
            });
        return Err(span_diag(span, message));
    }

    infer_callee_return(ctx.di, recv, m, ctx.extra_structs)
}
/// Only this immediate receiver position consumes a resolve. No expression
/// type is ever assigned to the borrowed instance or to the callback handle.
fn resolved_receiver<'a>(
    ctx: &MethodTypes<'_>,
    expr: &'a Expr,
) -> Result<Option<&'a str>, Diagnostic> {
    let Expr::MethodCall {
        receiver,
        method,
        type_args,
        args,
        span,
    } = expr
    else {
        return Ok(None);
    };
    let Expr::Variable { name, .. } = receiver.as_ref() else {
        return Ok(None);
    };
    let Some(scope) = bound_scope(ctx, name) else {
        return Ok(None);
    };
    let [target] = type_args.as_slice() else {
        return Err(span_diag(
            span,
            "スコープ引数には resolve<T>() の型引数が 1 個必要です",
        ));
    };
    if method != "resolve" || !args.is_empty() {
        return Err(span_diag(
            span,
            "スコープ引数には引数なしの resolve<T>() のみ使えます",
        ));
    }
    if !ctx.di.classes.contains_key(target) {
        return Err(span_diag(
            span,
            format!("resolve<{target}>: class `{target}` が見つかりません"),
        ));
    }
    if ctx
        .di
        .decorator_artifacts
        .class_scopes
        .get(target)
        .map(String::as_str)
        != Some(scope)
    {
        return Err(span_diag(
            span,
            format!(
                "resolve<{target}>: @Scoped({scope}) の class のみ解決できます（親の依存はコンストラクタで注入してください）"
            ),
        ));
    }
    Ok(Some(target))
}
