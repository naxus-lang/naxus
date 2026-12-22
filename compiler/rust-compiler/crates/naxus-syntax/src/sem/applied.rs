//! A generic factory can return a generic object and, in the same expression,
//! a method can read one of its fields. The object is not allocated: the call
//! reduces to the field's initial expression. Query templates stay on their
//! own path and are not recognized here.

use crate::ast::{ClassDecl, DeclKind, Expr, MethodDecl, Stmt};
use crate::di::ResolvedDi;
use crate::diagnostic::Diagnostic;
use crate::sem::generics::substitute_type_ref;
use crate::sem::types::{
    MethodTypes, ValType, infer_expr, primitive_name_to_val, private_field_type, split_angle_type,
};

pub(crate) fn try_infer(
    ctx: &mut MethodTypes<'_>,
    expr: &Expr,
    where_at: &str,
) -> Result<Option<ValType>, Diagnostic> {
    let Some(decoded) = decode(ctx.di, ctx.class, expr).map_err(|e| err(where_at, e))? else {
        return Ok(None);
    };
    let mut args = Vec::with_capacity(decoded.type_params.len());
    for (param, value) in &decoded.bindings {
        let ty = infer_expr(ctx, value, where_at)?;
        let name = type_name(&ty).map_err(|e| err(where_at, e))?;
        if let Some(previous) = args.iter().find(|(p, _)| p == param) {
            if previous.1 != name {
                return Err(err(
                    where_at,
                    format!("型パラメータ {param} の推論が一致しません"),
                ));
            }
        }
        args.push(((*param).to_string(), name));
    }
    for param in decoded.type_params {
        if !args.iter().any(|(name, _)| name == param) {
            return Err(err(
                where_at,
                format!("型パラメータ {param} を引数から推論できません"),
            ));
        }
    }
    let params: Vec<String> = decoded.type_params.iter().cloned().collect();
    let subst: Vec<String> = params
        .iter()
        .map(|p| {
            args.iter()
                .find(|(name, _)| name == p)
                .map(|(_, ty)| ty.clone())
                .unwrap()
        })
        .collect();
    let expect = substitute_type_ref(decoded.return_type, &params, &subst)
        .map_err(|d| err(where_at, d.message))?;
    let field = substitute_type_ref(decoded.field_type, &params, &subst)
        .map_err(|d| err(where_at, d.message))?;
    if expect != field {
        return Err(err(
            where_at,
            "メソッドの戻り型とフィールドの型が一致しません",
        ));
    }
    let expect_ty = val_of(ctx.di, &expect).map_err(|e| err(where_at, e))?;
    let got = infer_expr(ctx, decoded.value, where_at)?;
    if got != expect_ty {
        return Err(err(
            where_at,
            format!("フィールドの型が合いません（期待 {expect_ty:?}、いま {got:?}）"),
        ));
    }
    Ok(Some(got))
}

/// The expression a checked call reduces to. `None` when this is not the pattern.
pub fn generic_factory_value<'a>(
    di: &'a ResolvedDi,
    caller: &'a ClassDecl,
    expr: &'a Expr,
) -> Result<Option<&'a Expr>, String> {
    Ok(decode(di, caller, expr)?.map(|d| d.value))
}

pub(crate) fn is_expression_factory(di: &ResolvedDi, _class: &str, method: &MethodDecl) -> bool {
    if method.type_params.is_empty() {
        return false;
    }
    let Some(ret) = method.return_type_name.as_deref() else {
        return false;
    };
    generic_object(di, ret).is_some()
}

struct Decoded<'a> {
    value: &'a Expr,
    type_params: &'a [String],
    bindings: Vec<(&'a str, &'a Expr)>,
    return_type: &'a str,
    field_type: &'a str,
}

fn decode<'a>(
    di: &'a ResolvedDi,
    caller: &'a ClassDecl,
    expr: &'a Expr,
) -> Result<Option<Decoded<'a>>, String> {
    let Expr::MethodCall {
        receiver,
        method,
        type_args,
        args,
        ..
    } = expr
    else {
        return Ok(None);
    };
    let Expr::MethodCall {
        receiver: factory_recv,
        method: factory_method,
        type_args: factory_types,
        args: factory_args,
        ..
    } = receiver.as_ref()
    else {
        return Ok(None);
    };
    let Some(owner_name) = receiver_class(caller, factory_recv) else {
        return Ok(None);
    };
    let Some(owner) = di.classes.get(owner_name) else {
        return Ok(None);
    };
    let Some(factory) = owner.methods.iter().find(|m| m.name == *factory_method) else {
        return Ok(None);
    };
    if factory.type_params.is_empty() {
        return Ok(None);
    }
    let Some(ret) = factory.return_type_name.as_deref() else {
        return Ok(None);
    };
    let Some(object) = generic_object(di, ret) else {
        return Ok(None);
    };
    let reader = object
        .methods
        .iter()
        .find(|m| m.name == *method)
        .ok_or_else(|| format!("object {} にメソッド {method} がありません", object.name))?;
    if returned_field(&reader.body).is_none() {
        return Ok(None);
    }
    if !factory_types.is_empty() || !type_args.is_empty() {
        return Err("型引数は引数から推論します".into());
    }
    if !args.is_empty() {
        return Err(format!("{method}() に引数は指定できません"));
    }
    if !reader.type_params.is_empty() {
        return Err(format!(
            "{}.{} に型パラメータは指定できません",
            object.name, reader.name
        ));
    }
    let return_type = reader
        .return_type_name
        .as_deref()
        .ok_or_else(|| format!("{}.{} の戻り型を指定してください", object.name, reader.name))?;
    let Some(field) = returned_field(&reader.body) else {
        return Ok(None);
    };
    let field_type = private_field_type(object, field)
        .ok_or_else(|| format!("{} にフィールド {field} がありません", object.name))?;
    if factory_args.len() != factory.params.len() {
        return Err(format!("{} の引数の個数が合いません", factory.name));
    }
    let inits = factory_inits(factory, object, factory_args)?;
    let mut bindings = Vec::new();
    for (param, arg) in factory.params.iter().zip(factory_args.as_slice()) {
        if !factory.type_params.iter().any(|p| p == &param.type_name) {
            return Err(format!(
                "{} の引数型は型パラメータにしてください",
                factory.name
            ));
        }
        if param.is_variadic {
            return Err(format!(
                "{} のファクトリ引数は可変長にできません",
                factory.name
            ));
        }
        bindings.push((param.type_name.as_str(), arg));
    }
    let value = inits
        .get(field)
        .copied()
        .ok_or_else(|| format!("{} の初期化に {field} がありません", object.name))?;
    Ok(Some(Decoded {
        value,
        type_params: &factory.type_params,
        bindings,
        return_type,
        field_type,
    }))
}

fn generic_object<'a>(di: &'a ResolvedDi, type_name: &str) -> Option<&'a ClassDecl> {
    let base = split_angle_type(type_name)
        .map(|(base, _)| base)
        .unwrap_or_else(|| type_name.to_string());
    let class = di.classes.get(&base)?;
    (class.kind == DeclKind::Object && !class.type_params.is_empty()).then_some(class)
}

fn receiver_class<'a>(caller: &'a ClassDecl, recv: &Expr) -> Option<&'a str> {
    let Expr::Field { object, field } = recv else {
        return None;
    };
    if !matches!(object.as_ref(), Expr::This) {
        return None;
    }
    caller
        .ctor_params
        .iter()
        .find(|p| p.name == *field)
        .map(|p| p.type_name.as_str())
}

fn returned_field(body: &crate::ast::Block) -> Option<&str> {
    let [Stmt::Return(Expr::Field { object, field })] = body.stmts.as_slice() else {
        return None;
    };
    matches!(object.as_ref(), Expr::This).then_some(field.as_str())
}

fn factory_inits<'a>(
    factory: &'a MethodDecl,
    object: &ClassDecl,
    call_args: &'a [Expr],
) -> Result<std::collections::HashMap<&'a str, &'a Expr>, String> {
    let [
        Stmt::Return(Expr::New {
            type_name,
            type_args,
            entries,
            struct_fields,
            field_map: None,
            ..
        }),
    ] = factory.body.stmts.as_slice()
    else {
        return Err(format!(
            "{} は new {} の return のみ対応しています",
            factory.name, object.name
        ));
    };
    if type_name != &object.name || type_args != &factory.type_params || !entries.is_empty() {
        return Err(format!(
            "{} の型引数がファクトリと一致しません",
            object.name
        ));
    }
    if struct_fields.len() != object.instance_fields.len() {
        return Err(format!(
            "{} のフィールドをすべて初期化してください",
            object.name
        ));
    }
    let mut inits = std::collections::HashMap::new();
    for (name, value) in struct_fields {
        if private_field_type(object, name).is_none() {
            return Err(format!("{} にフィールド {name} がありません", object.name));
        }
        let value = match value {
            Expr::Variable { name: param, .. } => {
                let index = factory
                    .params
                    .iter()
                    .position(|p| p.name == *param)
                    .ok_or_else(|| {
                        format!("{} の初期値 {param} は引数ではありません", object.name)
                    })?;
                call_args
                    .get(index)
                    .ok_or_else(|| format!("{} の引数 {param} がありません", factory.name))?
            }
            Expr::String(_) | Expr::Number(_) | Expr::Int(_) | Expr::Bool(_) => value,
            _ => {
                return Err(format!("{}.{name} の初期値は引数か定数です", object.name));
            }
        };
        if inits.insert(name.as_str(), value).is_some() {
            return Err(format!("{}.{name} が重複しています", object.name));
        }
    }
    Ok(inits)
}

fn type_name(ty: &ValType) -> Result<String, String> {
    match ty {
        ValType::Double => Ok("double".into()),
        ValType::Number(n) => Ok(n.name().into()),
        ValType::Int => Ok("int".into()),
        ValType::Bool => Ok("boolean".into()),
        ValType::Decimal => Ok("decimal".into()),
        ValType::String => Ok("string".into()),
        ValType::Struct(name) => Ok(name.clone()),
        _ => Err("ファクトリの引数は double / int / boolean / string / struct です".into()),
    }
}

fn val_of(di: &ResolvedDi, name: &str) -> Result<ValType, String> {
    if let Some(ty) = primitive_name_to_val(name) {
        if ty != ValType::Native && ty != ValType::Void {
            return Ok(ty);
        }
    }
    if di.structs.contains_key(name) {
        return Ok(ValType::Struct(name.to_string()));
    }
    Err(format!("具体化できない型です: {name}"))
}

fn err(where_at: &str, message: impl Into<String>) -> Diagnostic {
    Diagnostic::new(format!("{where_at}: {}", message.into()))
}
