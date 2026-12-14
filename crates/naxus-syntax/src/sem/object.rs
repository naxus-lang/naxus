//! Runtime `object`: one owner, heap allocated, released with its owner.
//! Owned fields other than scalars and strings are fixed by `new`, so a
//! borrowed field can never be destroyed while a method is still using it.

use std::collections::HashSet;

use crate::ast::{Block, ClassDecl, DeclKind, Expr, MethodDecl, Stmt, StructField};
use crate::di::ResolvedDi;
use crate::diagnostic::Diagnostic;
use crate::sem::builtin::MAP_BUILTIN;
use crate::sem::types::{
    LIST_BUILTIN, MethodTypes, PRIMITIVE_NATIVE, ValType, method_return_type, split_angle_type,
    struct_field_decl_type,
};

/// Compile-time query builders are folded away and have no runtime layout.
pub fn runtime_object<'a>(di: &'a ResolvedDi, name: &str) -> Option<&'a ClassDecl> {
    di.classes
        .get(name)
        .filter(|c| c.kind == DeclKind::Object && c.type_params.is_empty())
}

pub fn is_runtime_object(di: &ResolvedDi, class: &ClassDecl) -> bool {
    runtime_object(di, &class.name).is_some()
}

/// Every field as a struct field. Codegen lays the object out from these.
pub fn object_layout_fields(class: &ClassDecl) -> Vec<StructField> {
    class
        .instance_fields
        .iter()
        .map(|f| {
            let (type_name, type_args) =
                split_angle_type(&f.type_name).unwrap_or_else(|| (f.type_name.clone(), Vec::new()));
            StructField {
                name: f.name.clone(),
                nullable: false,
                type_name,
                type_args,
            }
        })
        .collect()
}

pub fn object_field_type(
    di: &ResolvedDi,
    class: &ClassDecl,
    field: &str,
) -> Result<ValType, Diagnostic> {
    let decl = object_layout_fields(class)
        .into_iter()
        .find(|f| f.name == field)
        .ok_or_else(|| {
            Diagnostic::new(format!(
                "object {} にフィールド {field} がありません",
                class.name
            ))
        })?;
    let name = decl.type_name.as_str();
    if name == "NativeHandle" {
        return super::types::native_handle(di, &decl.type_args);
    }
    if name == PRIMITIVE_NATIVE {
        return Err(Diagnostic::new(format!(
            "object {}.{field}: native は class が所有してください（object は解放規約のない値を持てません）",
            class.name
        )));
    }
    if runtime_object(di, name).is_some() {
        return Ok(ValType::Object(name.to_owned()));
    }
    if let Some(dep) = di.classes.get(name) {
        if dep.kind == DeclKind::Class && !matches!(name, MAP_BUILTIN | LIST_BUILTIN) {
            return Ok(ValType::ClassInstance(name.to_owned()));
        }
    }
    struct_field_decl_type(&decl, di)
        .map_err(|d| Diagnostic::new(format!("object {}.{field}: {}", class.name, d.message)))
}

/// A chain method returns its receiver. The result is then a borrow of the
/// receiver, never a second owner.
pub fn returns_receiver(class: &ClassDecl, method: &MethodDecl) -> bool {
    class.kind == DeclKind::Object
        && block_returns(&method.body)
            .iter()
            .any(|e| matches!(e, Expr::This))
}

pub(super) fn block_returns(block: &Block) -> Vec<&Expr> {
    let mut out = Vec::new();
    for stmt in &block.stmts {
        stmt_returns(stmt, &mut out);
    }
    out
}

fn stmt_returns<'a>(stmt: &'a Stmt, out: &mut Vec<&'a Expr>) {
    match stmt {
        Stmt::Throw(_) => (),
        Stmt::Return(e) => out.push(e),
        Stmt::Match { arms, .. } => {
            for arm in arms {
                out.extend(block_returns(&arm.body));
            }
        }
        Stmt::If {
            then_branch,
            else_branch,
            ..
        } => {
            out.extend(block_returns(then_branch));
            if let Some(b) = else_branch {
                out.extend(block_returns(b));
            }
        }
        Stmt::For { body, .. } | Stmt::Block(body) | Stmt::WithScope { body, .. } => {
            out.extend(block_returns(body))
        }
        Stmt::Let { .. } | Stmt::Expr(_) | Stmt::SetField { .. } => {}
    }
}

pub(crate) fn validate_object(di: &ResolvedDi, class: &ClassDecl) -> Result<(), Diagnostic> {
    if !class.type_params.is_empty() {
        return Err(Diagnostic::new(format!(
            "object {}: 実行時のジェネリック object には未対応です",
            class.name
        )));
    }
    let mut seen = HashSet::new();
    for f in &class.instance_fields {
        if !seen.insert(f.name.as_str()) {
            return Err(Diagnostic::new(format!(
                "object {}: フィールド {} が重複しています",
                class.name, f.name
            )));
        }
        object_field_type(di, class, &f.name)?;
    }
    if owns_transitively(di, class, &class.name, &mut HashSet::new()) {
        return Err(Diagnostic::new(format!(
            "object {} が自分自身を所有しています（循環する所有は使えません）",
            class.name
        )));
    }
    for m in &class.methods {
        let returns = block_returns(&m.body);
        if returns.iter().any(|e| matches!(e, Expr::This))
            && !returns.iter().all(|e| matches!(e, Expr::This))
        {
            return Err(Diagnostic::new(format!(
                "object {}.{}(): `return this;` と他の値の return は混在できません",
                class.name, m.name
            )));
        }
    }
    Ok(())
}

fn owns_transitively(
    di: &ResolvedDi,
    class: &ClassDecl,
    target: &str,
    seen: &mut HashSet<String>,
) -> bool {
    for f in &class.instance_fields {
        let Ok(ValType::Object(child)) = object_field_type(di, class, &f.name) else {
            continue;
        };
        if child == target {
            return true;
        }
        if seen.insert(child.clone()) {
            if let Some(next) = runtime_object(di, &child) {
                if owns_transitively(di, next, target, seen) {
                    return true;
                }
            }
        }
    }
    false
}

/// The receiver type of a method call, when it is a runtime object.
pub(crate) fn object_receiver(types: &mut MethodTypes<'_>, receiver: &Expr) -> Option<String> {
    match crate::sem::types::infer_expr(types, receiver, "").ok()? {
        ValType::Object(name) => Some(name),
        _ => None,
    }
}

/// `x.add(1).add(2)` borrows `x`. Returns a description of a named root that
/// cannot give its ownership away through the chain.
pub(crate) fn borrowed_chain_root(types: &mut MethodTypes<'_>, expr: &Expr) -> Option<String> {
    let mut cur = expr;
    let mut chained = false;
    while let Expr::MethodCall {
        receiver,
        method,
        args,
        span,
        ..
    } = cur
    {
        let Some(owner) = object_receiver(types, receiver) else {
            break;
        };
        let Some(class) = runtime_object(types.di, &owner) else {
            break;
        };
        let Some(m) = super::overload::resolve_call(types, class, method, args, span, "")
            .ok()
            .flatten()
        else {
            break;
        };
        if !returns_receiver(class, m) {
            break;
        }
        chained = true;
        cur = receiver;
    }
    if !chained {
        return None;
    }
    match cur {
        Expr::Variable { name, .. } => Some(format!("`{name}`")),
        Expr::This => Some("this".into()),
        Expr::Field { field, .. } => Some(format!("`.{field}`")),
        Expr::New { .. } => None,
        Expr::MethodCall { .. } => None,
        _ => Some("式".into()),
    }
}

/// Type a call on an object receiver once its type is known.
pub(crate) fn infer_object_call(
    types: &mut MethodTypes<'_>,
    owner: &str,
    expr: &Expr,
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    let Expr::MethodCall {
        method,
        type_args,
        args,
        span,
        ..
    } = expr
    else {
        unreachable!("object call");
    };
    let di = types.di;
    let m = super::overload::resolve_call(types, &di.classes[owner], method, args, span, where_at)?
        .ok_or_else(|| {
            let mut d = Diagnostic::new(format!("object {owner} にメソッド {method} がありません"));
            if let Some(s) = span {
                d = d.at(*s);
            }
            d
        })?;
    if !type_args.is_empty() {
        return Err(Diagnostic::new(format!(
            "{where_at}: {owner}.{method} に型引数は付けられません"
        )));
    }
    method_return_type(di, owner, &m.name)
}
