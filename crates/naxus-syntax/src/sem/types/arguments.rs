use super::resolve::resolve_named_type;
use super::{
    Diagnostic, Expr, HashMap, MethodDecl, MethodParam, MethodTypes, PG_CONNECTION_BUILTIN,
    ResolvedDi, StructDecl, TypeRef, ValType, err, infer_expr, infer_receiver,
    method_arg_assignable, native_handle, primitive_name_to_val, resolve_type_ref, span_diag,
    split_angle_type,
};

fn method_variadic_param<'a>(method: &'a MethodDecl) -> Option<&'a MethodParam> {
    method.params.iter().find(|p| p.is_variadic)
}

fn method_min_argc(method: &MethodDecl) -> usize {
    method.params.iter().filter(|p| !p.is_variadic).count()
}

fn validate_method_arg_count(method: &MethodDecl, argc: usize) -> Result<(), Diagnostic> {
    let fixed = method_min_argc(method);
    let variadic = method_variadic_param(method);
    if let Some(v) = variadic {
        let min = if method.params.len() == 1 && v.is_variadic {
            1
        } else {
            fixed
        };
        if argc < min {
            return Err(Diagnostic::new(format!(
                "引数の個数が足りません（{} 個以上、いま: {} 個）",
                min, argc
            )));
        }
        return Ok(());
    }
    if argc != method.params.len() {
        return Err(Diagnostic::new(format!(
            "引数の個数が合いません（期待 {} 個、いま: {} 個）",
            method.params.len(),
            argc
        )));
    }
    Ok(())
}

pub(in crate::sem) fn method_argument(
    ctx: &mut MethodTypes<'_>,
    arg: &Expr,
    ty: &str,
    at: &str,
) -> Result<ValType, Diagnostic> {
    if ty.starts_with("NativeHandle<") {
        if !matches!(arg, Expr::Variable { .. }) {
            return Err(err(at, "NativeHandle の借用はローカル変数だけです"));
        }
        return infer_receiver(ctx, arg, at);
    }
    infer_expr(ctx, arg, at)
}

pub fn check_method_call_args(
    ctx: &mut MethodTypes<'_>,
    owner: &str,
    method: &MethodDecl,
    args: &[Expr],
    span: &Option<crate::ast::SourceSpan>,
    where_at: &str,
    di: &ResolvedDi,
) -> Result<(), Diagnostic> {
    validate_method_arg_count(method, args.len())
        .map_err(|d| span_diag(span, format!("{owner}.{}: {}", method.name, d.message)))?;
    let param_tys = method_param_types(di, method)?;
    let fixed_params: Vec<&MethodParam> = method.params.iter().filter(|p| !p.is_variadic).collect();
    let var_param = method_variadic_param(method);
    for (i, arg) in args.iter().enumerate() {
        let p = if i < fixed_params.len() {
            fixed_params[i]
        } else {
            var_param
                .ok_or_else(|| Diagnostic::new("内部エラー: 残余仮引数がありません".to_string()))?
        };
        let at = method_argument(ctx, arg, &p.type_name, where_at)?;
        let expected = param_tys
            .get(&p.name)
            .cloned()
            .ok_or_else(|| Diagnostic::new("内部エラー: 仮引数型がありません".to_string()))?;
        if !method_arg_assignable(&expected, &at) {
            return Err(span_diag(
                span,
                format!(
                    "引数 `{}` の型が合いません（期待 {expected:?}、いま {at:?}）",
                    p.name
                ),
            ));
        }
    }
    Ok(())
}

pub fn method_param_types(
    di: &ResolvedDi,
    method: &MethodDecl,
) -> Result<HashMap<String, ValType>, Diagnostic> {
    let mut m = HashMap::new();
    for p in &method.params {
        let ty = if p.type_name == "Error" {
            ValType::Error
        } else {
            resolve_method_param_type(di, &p.type_name)?
        };
        m.insert(p.name.clone(), ty);
    }
    Ok(m)
}

pub(super) fn resolve_method_param_type(
    di: &ResolvedDi,
    type_name: &str,
) -> Result<ValType, Diagnostic> {
    if let Some((name, args)) = split_angle_type(type_name)
        && name == "NativeHandle"
    {
        return native_handle(di, &args);
    }
    if let Some((name, type_args)) = split_angle_type(type_name) {
        return resolve_type_ref(di, &TypeRef { name, type_args });
    }
    let nullable = type_name.ends_with('?') && !type_name.ends_with("?>");
    let base = if nullable {
        &type_name[..type_name.len().wrapping_sub(1)]
    } else {
        type_name
    };
    if nullable && di.views.contains_key(base) {
        return Err(Diagnostic::new("nullable view は使用できません"));
    }
    if nullable && di.structs.get(base).is_some_and(StructDecl::is_enum) {
        return Err(Diagnostic::new("nullable enum は未対応です"));
    }
    if base == PG_CONNECTION_BUILTIN {
        let inner = ValType::PgConnectionInstance;
        return if nullable {
            Ok(ValType::Nullable(Box::new(inner)))
        } else {
            Ok(inner)
        };
    }
    let inner = if let Some(v) = primitive_name_to_val(base) {
        v
    } else {
        resolve_named_type(di, base)?
    };
    if matches!(inner, ValType::Object(_)) {
        if nullable {
            return Err(Diagnostic::new(format!(
                "メソッド仮引数の nullable object `{base}` は未対応です"
            )));
        }
        return Ok(inner);
    }
    if di.classes.contains_key(base) {
        return Err(Diagnostic::new(format!(
            "メソッド仮引数にクラス型 `{base}` は使えません（struct・プリミティブ・nullable・PgConnection のみ）"
        )));
    }
    if nullable {
        Ok(ValType::Nullable(Box::new(inner)))
    } else {
        Ok(inner)
    }
}

pub(super) fn method_param_set(
    di: &ResolvedDi,
    method: &MethodDecl,
) -> Result<HashMap<String, ValType>, Diagnostic> {
    method_param_types(di, method)
}
