//! Runtime method overloads. A source identifier cannot contain a dot.
//! Assign a unique key before decorators, DI and HTTP collect method metadata.
use super::types::{MethodTypes, infer_expr, method_arg_assignable, method_param_types};
use crate::ast::{ClassDecl, DeclKind, Expr, MethodDecl, SourceSpan};
use crate::di::ResolvedDi;
use crate::{Diagnostic, ValType};
use std::collections::{HashMap, HashSet};

pub(crate) fn source_name(key: &str) -> &str {
    key.split_once('.').map_or(key, |(name, _)| name)
}

pub(crate) fn prepare(class: &mut ClassDecl) -> Result<(), String> {
    let mut counts = HashMap::new();
    for m in &class.methods {
        *counts.entry(m.name.clone()).or_insert(0usize) += 1;
    }
    let mut seen = HashSet::new();
    for m in &class.methods {
        if counts[&m.name] < 2 {
            continue;
        }
        let types = m
            .params
            .iter()
            .map(|p| p.type_name.as_str())
            .collect::<Vec<_>>();
        if !seen.insert((&m.name, types.clone())) {
            return Err(class.locate(
                m.span,
                format!(
                    "{}.{}({}) が重複しています。引数名や戻り型だけでは区別できません",
                    class.name,
                    m.name,
                    types.join(", ")
                ),
            ));
        }
        if class.kind == DeclKind::Namespace
            || !class.type_params.is_empty()
            || super::decorators::is_decorator_definition_class(class)
            || !m.type_params.is_empty()
            || m.params.iter().any(|p| p.is_variadic)
        {
            return Err(class.locate(
                m.span,
                format!(
                    "{}.{}: オーバーロードは固定引数の実行時メソッドに対応しています",
                    class.name, m.name
                ),
            ));
        }
    }
    for (i, m) in class.methods.iter_mut().enumerate() {
        // Preserve well-known entry symbols even when the same source name
        // is also used for ordinary calls with a different signature.
        let implicit = (class.name == "App" && m.name == "run" && m.params.is_empty())
            || (m.name == crate::HTTP_HANDLE_METHOD
                && matches!(m.params.as_slice(), [p] if p.type_name == crate::HTTP_REQUEST_STRUCT));
        if !implicit && counts[&m.name] > 1 {
            m.name.push_str(&format!(".{i}"));
        }
    }
    Ok(())
}

fn overloaded(class: &ClassDecl, name: &str) -> bool {
    class
        .methods
        .iter()
        .any(|m| m.name != name && source_name(&m.name) == name)
}

fn signature(method: &MethodDecl) -> String {
    let params = method
        .params
        .iter()
        .map(|p| p.type_name.as_str())
        .collect::<Vec<_>>();
    format!("{}({})", source_name(&method.name), params.join(", "))
}

/// Resolve a call using the same exact argument types for inference and emission.
/// Generated calls can also supply a unique key directly.
pub fn select_method<'a>(
    di: &ResolvedDi,
    class: &'a ClassDecl,
    name: &str,
    args: &[ValType],
) -> Result<&'a MethodDecl, Diagnostic> {
    let mut selected = None;
    for m in &class.methods {
        if m.name != name && source_name(&m.name) != name {
            continue;
        }
        if m.params.len() != args.len() {
            continue;
        }
        let types = method_param_types(di, m)?;
        if m.params
            .iter()
            .zip(args)
            .all(|(p, got)| method_arg_assignable(&types[&p.name], got))
        {
            if selected.is_some() {
                return Err(Diagnostic::new(format!(
                    "{}.{} の呼び出しが曖昧です",
                    class.name, name
                )));
            }
            selected = Some(m);
        }
    }
    selected.ok_or_else(|| {
        let signatures = class
            .methods
            .iter()
            .filter(|m| source_name(&m.name) == name)
            .map(signature)
            .collect::<Vec<_>>();
        Diagnostic::new(format!(
            "{}.{} に引数 {args:?} と一致するオーバーロードがありません。候補: {}",
            class.name,
            name,
            signatures.join(", ")
        ))
    })
}

pub(crate) fn resolve_call<'a>(
    ctx: &mut MethodTypes<'_>,
    class: &'a ClassDecl,
    name: &str,
    args: &[Expr],
    span: &Option<SourceSpan>,
    at: &str,
) -> Result<Option<&'a MethodDecl>, Diagnostic> {
    if !overloaded(class, name) {
        let Some(m) = class.methods.iter().find(|m| m.name == name) else {
            return Ok(None);
        };
        if !super::applied::is_expression_factory(ctx.di, &class.name, m) {
            super::types::check_method_call_args(ctx, &class.name, m, args, span, at, ctx.di)?;
        }
        return Ok(Some(m));
    }
    let types = args
        .iter()
        .map(|a| infer_expr(ctx, a, at))
        .collect::<Result<Vec<_>, _>>()?;
    select_method(ctx.di, class, name, &types)
        .map(Some)
        .map_err(|d| if let Some(s) = span { d.at(*s) } else { d })
}
