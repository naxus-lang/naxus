use super::ffi::infer_extern_call;
use super::fields::field_type_in_ctx;
use super::{
    Diagnostic, Expr, HashMap, MethodTypes, ValType, err, format_val_type, infer_expr,
    is_condition_type, span_diag, val_types_assignable,
};

pub(super) fn check_struct_literal(
    ctx: &mut MethodTypes<'_>,
    type_name: &str,
    fields: &[(String, Expr)],
    where_at: &str,
) -> Result<(), Diagnostic> {
    check_literal_fields(ctx, type_name, fields, where_at, HashMap::new())
}

// Inference has already visited the initializers of an implicit application.
// Reuse their types so nested constructors are not rechecked at every level.
fn check_literal_fields(
    ctx: &mut MethodTypes<'_>,
    type_name: &str,
    fields: &[(String, Expr)],
    where_at: &str,
    mut inferred: HashMap<String, ValType>,
) -> Result<(), Diagnostic> {
    let st = lookup_struct_decl(ctx, type_name)
        .ok_or_else(|| Diagnostic::new(format!("{where_at}: 未知の struct です: {type_name}")))?
        .clone();
    for decl in &st.fields {
        let Some((_, lit_expr)) = fields.iter().find(|(n, _)| n == &decl.name) else {
            if decl.nullable {
                continue;
            }
            return Err(Diagnostic::new(format!(
                "{where_at}: struct {type_name} のリテラルにフィールド `{}` がありません",
                decl.name
            )));
        };
        let expected = field_type_in_ctx(ctx, decl)?;
        if matches!(lit_expr, Expr::Null) {
            if !decl.nullable {
                return Err(Diagnostic::new(format!(
                    "{where_at}: struct {type_name}.{} は null を許しません",
                    decl.name
                )));
            }
            continue;
        }
        let lit_expr = if decl.nullable
            && let Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } = lit_expr
            && matches!(**then_expr, Expr::Null)
        {
            if !is_condition_type(&infer_expr(ctx, cond, where_at)?) {
                return Err(err(where_at, "nullable フィールドの条件が不正です"));
            }
            else_expr.as_ref()
        } else {
            lit_expr
        };
        let got = match inferred.remove(&decl.name) {
            Some(ty) => ty,
            None => infer_expr(ctx, lit_expr, where_at)?,
        };
        match &expected {
            ValType::Nullable(inner) => {
                if got != **inner {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: struct {type_name}.{} の型が一致しません（期待 {inner:?}、いま {got:?}）",
                        decl.name
                    )));
                }
            }
            other => {
                if got != *other {
                    return Err(Diagnostic::new(format!(
                        "{where_at}: struct {type_name}.{} の型が一致しません（期待 {other:?}、いま {got:?}）",
                        decl.name
                    )));
                }
            }
        }
    }
    for (extra, _) in fields {
        if !st.fields.iter().any(|f| f.name == *extra) {
            return Err(Diagnostic::new(format!(
                "{where_at}: struct {type_name} にフィールド `{extra}` はありません"
            )));
        }
    }
    Ok(())
}

pub(super) fn lookup_struct_decl<'a>(
    ctx: &'a MethodTypes<'_>,
    name: &str,
) -> Option<&'a crate::ast::StructDecl> {
    ctx.di
        .structs
        .get(name)
        .or_else(|| ctx.extra_structs.get(name))
}

pub(super) fn infer_new_object(
    ctx: &mut MethodTypes<'_>,
    type_name: &str,
    type_args: &[String],
    entries: &[(Expr, Expr)],
    fields: &[(String, Expr)],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if !entries.is_empty() || !type_args.is_empty() {
        return Err(span_diag(
            span,
            format!("object の初期化は `new {type_name} {{ field: … }}` 形式です"),
        ));
    }
    let class = ctx.di.classes[type_name].clone();
    for decl in &class.instance_fields {
        let Some((_, value)) = fields.iter().find(|(n, _)| *n == decl.name) else {
            return Err(span_diag(
                span,
                format!("new {type_name}: フィールド `{}` がありません", decl.name),
            ));
        };
        let expected = crate::sem::object::object_field_type(ctx.di, &class, &decl.name)
            .map_err(|d| span_diag(span, d.message))?;
        let got = if matches!(expected, ValType::NativeHandle(_)) {
            let Expr::Call { callee, args } = value else {
                return Err(span_diag(
                    span,
                    "NativeHandle は取得用 extern の呼び出しで直接初期化してください",
                ));
            };
            infer_extern_call(ctx, callee, args, where_at)?
        } else {
            infer_expr(ctx, value, where_at)?
        };
        if !val_types_assignable(ctx.di, &expected, &got) {
            return Err(span_diag(
                span,
                format!(
                    "new {type_name}: `{}` の型が一致しません（期待 {}、いま {}）",
                    decl.name,
                    format_val_type(&expected),
                    format_val_type(&got)
                ),
            ));
        }
    }
    if let Some((extra, _)) = fields
        .iter()
        .find(|(n, _)| !class.instance_fields.iter().any(|f| f.name == *n))
    {
        return Err(span_diag(
            span,
            format!("object {type_name} にフィールド `{extra}` はありません"),
        ));
    }
    Ok(ValType::Object(type_name.to_string()))
}

pub(super) fn infer_new_struct(
    ctx: &mut MethodTypes<'_>,
    type_name: &str,
    type_args: &[String],
    entries: &[(Expr, Expr)],
    struct_fields: &[(String, Expr)],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if !entries.is_empty() {
        return Err(span_diag(
            span,
            "struct の初期化は `new Point { x: …, y: … }` 形式です（Map の `(key, value)` 構文ではありません）",
        ));
    }
    let decl = ctx
        .di
        .structs
        .get(type_name)
        .ok_or_else(|| span_diag(span, format!("struct `{type_name}` が見つかりません")))?;
    if decl.is_enum() {
        return Err(span_diag(
            span,
            "enum は new を使わず選択肢を指定してください",
        ));
    }
    let mut inferred_fields = HashMap::new();
    let inst_name = if decl.type_params.is_empty() {
        if !type_args.is_empty() {
            return Err(span_diag(
                span,
                format!("struct `{type_name}` に型引数は付けられません"),
            ));
        }
        type_name.to_string()
    } else {
        let inferred;
        let type_args = if type_args.is_empty() {
            inferred = crate::sem::specialize::struct_args(
                ctx,
                decl,
                struct_fields,
                where_at,
                &mut inferred_fields,
            )
            .map_err(|d| span_diag(span, d.message))?;
            &inferred
        } else {
            type_args
        };
        let name = crate::sem::generics::ensure_monomorph_in_map(
            ctx.extra_structs,
            &ctx.di.structs,
            decl,
            type_args,
        )
        .map_err(|d| span_diag(span, d.message))?;
        if let Some(uses) = ctx.uses.as_deref_mut() {
            uses.constructed(*span, &name);
        }
        name
    };
    check_literal_fields(ctx, &inst_name, struct_fields, where_at, inferred_fields)?;
    Ok(ValType::Struct(inst_name))
}
