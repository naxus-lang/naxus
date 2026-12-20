use super::binary::infer_binary;
use super::call::infer_call;
use super::collections::{infer_index, infer_new_map};
use super::construct::{infer_new_object, infer_new_struct};
use super::fields::infer_field;
use super::method_call::infer_method_call;
use super::{
    ClassDecl, DeclKind, Diagnostic, Expr, LIST_BUILTIN, MAP_BUILTIN, MethodTypes, Stmt, TypeRef,
    ValType, bound_scope, err, is_condition_type, resolve_type_ref, span_diag, view_field_type,
};

fn infer_anon_struct_lit(
    ctx: &mut MethodTypes<'_>,
    fields: &[(String, Expr)],
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    let mut out = Vec::with_capacity(fields.len());
    for (name, expr) in fields {
        let ty = infer_expr(ctx, expr, where_at)?;
        if matches!(
            ty,
            ValType::View(_) | ValType::Ref(_) | ValType::MutRef(_) | ValType::Slice(_)
        ) {
            return Err(err(where_at, "借用値は匿名 struct に保持できません"));
        }
        out.push((name.clone(), ty));
    }
    Ok(ValType::AnonStruct(out))
}

pub(super) fn unfinished_generic_object(class: &ClassDecl) -> Option<String> {
    if class.kind != DeclKind::Object || class.type_params.is_empty() {
        return None;
    }
    let terminal = class.methods.iter().find(|method| {
        method.params.is_empty()
            && !matches!(method.body.stmts.last(), Some(Stmt::Return(Expr::This)))
            && method.body.stmts.iter().any(|stmt| match stmt {
                Stmt::Return(expr) | Stmt::Expr(expr) | Stmt::SetField { value: expr, .. } => {
                    folds_to_value(expr)
                }
                Stmt::Let {
                    init: Some(expr), ..
                } => folds_to_value(expr),
                _ => false,
            })
    });
    Some(match terminal {
        Some(method) => format!(
            "ジェネリック object は .{}() まで同じ式で完結させてください",
            method.name
        ),
        None => "ジェネリック object は同じ式でメソッドを呼んでください".to_string(),
    })
}

fn folds_to_value(expr: &Expr) -> bool {
    match expr {
        Expr::Binary { .. } | Expr::MethodCall { .. } | Expr::Call { .. } => true,
        Expr::Field { object, .. } => folds_to_value(object),
        _ => false,
    }
}

pub(crate) fn infer_expr(
    ctx: &mut MethodTypes<'_>,
    expr: &Expr,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    let ty = infer_receiver(ctx, expr, where_at)?;
    if matches!(ty, ValType::NativeHandle(_))
        && !matches!(expr,Expr::Call{callee,..} if ctx.di.extern_fns.get(callee).is_some_and(|f|f.c_abi))
    {
        return Err(err(
            where_at,
            "NativeHandle は object フィールドの直接初期化と extern 引数への借用だけに使えます",
        ));
    }
    if let ValType::ClassInstance(name) = &ty {
        if let Some(class) = ctx.di.classes.get(name) {
            if let Some(message) = unfinished_generic_object(class) {
                return Err(err(where_at, message));
            }
        }
    }
    Ok(ty)
}

pub(in crate::sem) fn infer_receiver(
    ctx: &mut MethodTypes<'_>,
    expr: &Expr,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    match expr {
        Expr::Arrow { .. } => Err(err(
            where_at,
            "アロー関数は並行処理 API の引数に限定されます",
        )),
        Expr::Variant {
            name,
            variant,
            args,
            span,
        } => crate::sem::enums::construct(ctx, name, variant, args.as_deref(), where_at)
            .map_err(|d| if d.line.is_some() { d } else { d.at(*span) }),
        Expr::Number(_) => Ok(ValType::Double),
        Expr::Int(_) => Ok(ValType::Int),
        Expr::Bool(_) => Ok(ValType::Bool),
        Expr::Null => Err(err(
            where_at,
            "null リテラルは struct 初期化など期待型が決まる文脈でのみ使えます",
        )),
        Expr::String(_) => Ok(ValType::String),
        Expr::This => {
            if ctx
                .di
                .decorator_artifacts
                .class_scopes
                .contains_key(&ctx.class.name)
            {
                return Err(err(
                    where_at,
                    "スコープ所有の this は生の参照として渡せません",
                ));
            }
            if crate::sem::object::is_runtime_object(ctx.di, ctx.class) {
                return Ok(ValType::Object(ctx.class.name.clone()));
            }
            Ok(ValType::ClassInstance(ctx.class.name.clone()))
        }
        Expr::Variable { name, span } => {
            if bound_scope(ctx, name).is_some() {
                return Err(span_diag(
                    span,
                    format!("スコープ引数 `{name}` は resolve<T>() の受け手としてのみ使えます"),
                ));
            }
            if let Some(ty) = ctx.params.get(name) {
                return Ok(ty.clone());
            }
            if let Some(ty) = ctx.locals.get(name) {
                return Ok(ty.clone());
            }
            if ctx.di.imported_globals.contains_key(name) {
                return Err(span_diag(
                    span,
                    format!("コンパイル時定数 `{name}` を実行時の値として取り出せません"),
                ));
            }
            if name == MAP_BUILTIN {
                return Err(span_diag(
                    span,
                    "組み込み Map は `new Map<…> { … }` で作ってください（import 不要）",
                ));
            }
            Err(span_diag(
                span,
                format!("未定義の変数です: {name}（{where_at}）"),
            ))
        }
        Expr::Binary { op, left, right } => infer_binary(ctx, op, left, right, where_at),
        Expr::Ternary {
            cond,
            then_expr,
            else_expr,
        } => {
            let ct = infer_expr(ctx, cond, where_at)?;
            if !is_condition_type(&ct) {
                return Err(err(
                    where_at,
                    "条件式には数値または boolean が必要です".to_string(),
                ));
            }
            let tt = infer_expr(ctx, then_expr, where_at)?;
            if matches!(tt, ValType::View(_) | ValType::Ref(_) | ValType::MutRef(_)) {
                return Err(err(where_at, "参照は条件式から取り出せません"));
            }
            let et = infer_expr(ctx, else_expr, where_at)?;
            if tt != et {
                return Err(err(where_at, "三項演算子の両分支の型が一致しません"));
            }
            Ok(tt)
        }
        Expr::Index { object, index } => infer_index(ctx, object, index, false, where_at),
        Expr::IndexAssign {
            object,
            index,
            value,
        } => {
            let expected = infer_index(ctx, object, index, true, where_at)?;
            let got = infer_expr(ctx, value, where_at)?;
            if got != expected {
                return Err(err(
                    where_at,
                    format!("添字への代入の型が一致しません（期待 {expected:?}、いま {got:?}）"),
                ));
            }
            Ok(ValType::Void)
        }
        Expr::Field { object, field } => infer_field(ctx, object, field, where_at),
        Expr::StructLit { type_name, .. } => Err(err(
            where_at,
            format!(
                "`{type_name} {{ … }}` は使えません。`new {type_name} {{ … }}` を使ってください"
            ),
        )),
        Expr::AnonStructLit { fields } => infer_anon_struct_lit(ctx, fields, where_at),
        Expr::New {
            type_name,
            type_args,
            entries,
            struct_fields,
            field_map,
            span,
            ..
        } => {
            if (matches!(type_name.as_str(), "List" | "Map")
                || crate::sem::object::runtime_object(ctx.di, type_name).is_some())
                && let Some(uses) = ctx.uses.as_deref_mut()
            {
                uses.allocation_errors = true;
            }
            if let Some(view) = ctx.di.views.get(type_name) {
                if !type_args.is_empty()
                    || !entries.is_empty()
                    || field_map.is_some()
                    || view.fields.len() != struct_fields.len()
                {
                    return Err(err(where_at, "view の全フィールドを指定してください"));
                }
                let mut seen = std::collections::HashSet::new();
                for (n, e) in struct_fields {
                    let f = view
                        .fields
                        .iter()
                        .find(|f| f.name == *n)
                        .ok_or_else(|| err(where_at, "未知の view フィールド"))?;
                    let t = view_field_type(ctx.di, f)?;
                    if !seen.insert(n) || infer_expr(ctx, e, where_at)? != t {
                        return Err(err(
                            where_at,
                            "view のフィールドが重複しているか型が一致しません",
                        ));
                    }
                    if matches!(t, ValType::Slice(_))
                        && !matches!(e, Expr::Variable { .. })
                        && !matches!(e,Expr::MethodCall{receiver,method,..} if method=="slice" && matches!(receiver.as_ref(),Expr::Variable{..}))
                    {
                        return Err(err(
                            where_at,
                            "view の Slice には名前のある参照元が必要です",
                        ));
                    }
                }
                return Ok(ValType::View(type_name.clone()));
            }
            if type_name == "Array" {
                if !struct_fields.is_empty() || field_map.is_some() || !entries.is_empty() {
                    return Err(err(
                        where_at,
                        "Array の初期値は配列リテラルで指定してください",
                    ));
                }
                return crate::sem::array::sequence_type(type_name, type_args);
            }
            if field_map.is_some() {
                return Err(span_diag(
                    span,
                    "mapFields は namespace の定数生成でのみ使えます",
                ));
            }
            if ctx.di.classes.get(type_name).is_some_and(|class| {
                class.kind == DeclKind::Object && !class.type_params.is_empty()
            }) {
                return Err(span_diag(
                    span,
                    format!("object {type_name}: 実行時のジェネリック object には未対応です"),
                ));
            }
            if type_name == LIST_BUILTIN {
                if !entries.is_empty() || !struct_fields.is_empty() {
                    return Err(span_diag(span, "List の初期化には {} を指定してください"));
                }
                resolve_type_ref(
                    ctx.di,
                    &TypeRef {
                        name: type_name.clone(),
                        type_args: type_args.clone(),
                    },
                )
            } else if type_name == MAP_BUILTIN {
                infer_new_map(
                    ctx,
                    type_name,
                    type_args,
                    entries,
                    struct_fields,
                    span,
                    where_at,
                )
            } else if crate::sem::object::runtime_object(ctx.di, type_name).is_some() {
                infer_new_object(
                    ctx,
                    type_name,
                    type_args,
                    entries,
                    struct_fields,
                    span,
                    where_at,
                )
            } else {
                infer_new_struct(
                    ctx,
                    type_name,
                    type_args,
                    entries,
                    struct_fields,
                    span,
                    where_at,
                )
            }
        }
        Expr::ArrayLit { elements } => crate::sem::array::literal(ctx, elements, where_at),
        Expr::MethodCall { .. } => infer_method_call(ctx, expr, where_at),
        Expr::Call { callee, args } => infer_call(ctx, callee, args, where_at),
        Expr::Assign { name, value } => {
            if bound_scope(ctx, name).is_some() {
                return Err(err(
                    where_at,
                    format!("スコープ引数 `{name}` に代入できません"),
                ));
            }
            let vt = infer_expr(ctx, value, where_at)?;
            let local = ctx.locals.get(name).ok_or_else(|| {
                err(
                    where_at,
                    format!("代入先のローカル変数がありません: {name}"),
                )
            })?;
            if *local != vt {
                return Err(err(
                    where_at,
                    format!("変数 {name} への代入の型が一致しません"),
                ));
            }
            if matches!(local, ValType::Nullable(_)) {
                return Err(err(where_at, "nullable 変数への再代入には未対応です"));
            }
            Ok(vt)
        }
    }
}
