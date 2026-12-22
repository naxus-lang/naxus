//! 宣言から検証したクエリの投影を `List` として推論する。

use crate::ast::{Expr, StructDecl};
use crate::diagnostic::Diagnostic;
use crate::sem::const_query::plan::plan_with_bindings;
use crate::sem::types::{MethodTypes, ValType, scope_binding_key, struct_field_decl_type};

fn err(where_at: &str, msg: impl Into<String>) -> Diagnostic {
    Diagnostic::new(format!("{}: {}", where_at, msg.into()))
}

pub fn try_infer_const_query_return(
    ctx: &mut MethodTypes<'_>,
    call: &Expr,
    where_at: &str,
) -> Result<Option<ValType>, Diagnostic> {
    let plan = plan_with_bindings(ctx.di, Some(ctx.class), call, |name| {
        ctx.params.contains_key(name)
            || ctx.locals.contains_key(name)
            || ctx.locals.contains_key(&scope_binding_key(name))
    })
    .map_err(|e| err(where_at, e))?;
    let Some(plan) = plan else {
        return Ok(None);
    };
    if plan.returns_text {
        return Ok(Some(ValType::String));
    }
    if plan.direct
        && let Some(uses) = ctx.uses.as_deref_mut()
        && let Expr::MethodCall {
            span: Some(span), ..
        } = call
    {
        uses.projections.push((
            *span,
            super::super::specialize::projection(
                &plan.owner_type,
                plan.call_method,
                &plan.row_struct,
            ),
        ));
    }
    let mut fields = Vec::with_capacity(plan.fields.len());
    for f in &plan.fields {
        fields.push((f.name.clone(), struct_field_decl_type(f, ctx.di)?));
    }
    if !ctx.di.structs.contains_key(&plan.row_struct) {
        ctx.extra_structs
            .entry(plan.row_struct.clone())
            .or_insert_with(|| StructDecl {
                is_view: false,
                variants: Vec::new(),
                application: None,
                name: plan.row_struct.clone(),
                type_params: vec![],
                decorators: vec![],
                fields: plan.fields,
            });
    }
    Ok(Some(ValType::ListInstance {
        element_type: plan.row_struct,
        anon_element: Some(Box::new(ValType::AnonStruct(fields))),
    }))
}
