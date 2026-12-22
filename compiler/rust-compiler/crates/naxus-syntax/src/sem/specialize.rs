//! Bind generic parameters from arguments, then check a concrete method body
//! once per declaration and argument vector. No type lookup at runtime.
mod rewrite;

use super::generics::{concrete_type, encode_args, substitute_type_ref};
use super::types::{
    MethodTypes, ValType, format_val_type, infer_expr, is_primitive_type, split_angle_type,
};
use crate::ast::{ClassDecl, DeclKind, Expr, MethodDecl, SourceSpan, StructDecl};
use crate::{Diagnostic, di::ResolvedDi};
use std::collections::{BTreeMap, HashMap, HashSet};

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub(super) struct Instance {
    pub owner: String,
    pub method: String,
    args: Vec<String>,
}

pub(super) fn projection(owner: &str, method: &str, row: &str) -> Instance {
    Instance {
        owner: owner.into(),
        method: method.into(),
        args: vec![row.into()],
    }
}
impl Instance {
    pub(super) fn symbol(&self) -> String {
        format!("{}.generic.{}", self.method, encode_args(&self.args))
    }

    pub fn label(&self) -> String {
        format!("{}.{}<{}>", self.owner, self.method, self.args.join(", "))
    }

    pub fn instantiate(&self, di: &mut ResolvedDi) -> Result<MethodDecl, Diagnostic> {
        let mut m = di.classes[&self.owner]
            .methods
            .iter()
            .find(|m| m.name == self.method)
            .expect("checked template")
            .clone();
        m.name = self.symbol();
        let params = std::mem::take(&mut m.type_params);
        rewrite::prepare(&mut m, &params, &self.args, &mut di.structs)?;
        Ok(m)
    }
}

// Call sites are local to one checked method, including when several
// instantiations use the same spans in the source template.
#[derive(Default)]
pub(super) struct Uses {
    pub allocation_errors: bool,
    pub projections: Vec<(SourceSpan, Instance)>,
    calls: BTreeMap<(u32, u32), Instance>,
    constructors: BTreeMap<(u32, u32), String>,
}

impl Uses {
    pub fn calls(&self) -> impl Iterator<Item = (SourceSpan, &Instance)> {
        self.calls
            .iter()
            .map(|(&(line, column), key)| (SourceSpan { line, column }, key))
            .chain(self.projections.iter().map(|(span, k)| (*span, k)))
    }
    pub fn constructed(&mut self, span: Option<SourceSpan>, name: &str) {
        if let Some(s) = span {
            self.constructors.insert((s.line, s.column), name.into());
        }
    }
    pub fn apply(&self, m: &mut MethodDecl) {
        rewrite::apply(m, self);
    }
}

fn application(ctx: &MethodTypes<'_>, ty: &str) -> Option<(String, Vec<String>)> {
    if let Some(parts) = split_angle_type(ty) {
        return Some(parts);
    }
    let decl = ctx
        .extra_structs
        .get(ty)
        .or_else(|| ctx.di.structs.get(ty))?;
    let app = decl.application.as_ref()?;
    Some((app.name.clone(), app.type_args.clone()))
}

struct Bindings<'a> {
    params: &'a [String],
    values: HashMap<String, String>,
}

impl<'a> Bindings<'a> {
    fn new(params: &'a [String]) -> Self {
        Self {
            params,
            values: HashMap::new(),
        }
    }

    fn unify(
        &mut self,
        ctx: &MethodTypes<'_>,
        pattern: &str,
        actual: &str,
    ) -> Result<(), Diagnostic> {
        if self.params.iter().any(|p| p == pattern) {
            if let Some(old) = self.values.get(pattern) {
                if old != actual {
                    return Err(Diagnostic::new(format!(
                        "型パラメータ {pattern} が一致しません（{old} と {actual}）"
                    )));
                }
            } else {
                self.values.insert(pattern.into(), actual.into());
            }
            return Ok(());
        }
        if pattern == actual {
            return Ok(());
        }
        if let (Some((a, left)), Some((b, right))) =
            (split_angle_type(pattern), application(ctx, actual))
        {
            if a == b && left.len() == right.len() {
                for (p, v) in left.iter().zip(right) {
                    self.unify(ctx, p, &v)?;
                }
                return Ok(());
            }
        }
        Err(Diagnostic::new(format!(
            "型が一致しません（期待 {pattern}、実際 {actual}）"
        )))
    }

    fn finish(&self, name: &str) -> Result<Vec<String>, Diagnostic> {
        let mut args = Vec::with_capacity(self.params.len());
        for param in self.params {
            let Some(value) = self.values.get(param) else {
                let params = self.params.join(", ");
                return Err(Diagnostic::new(format!(
                    "{name} の型パラメータ {param} を推論できません。{name}<{params}> の型引数を明示してください"
                )));
            };
            args.push(value.clone());
        }
        Ok(args)
    }
}

pub(super) fn struct_args(
    ctx: &mut MethodTypes<'_>,
    decl: &StructDecl,
    fields: &[(String, Expr)],
    at: &str,
    inferred_fields: &mut HashMap<String, ValType>,
) -> Result<Vec<String>, Diagnostic> {
    let mut bindings = Bindings::new(&decl.type_params);
    for field in &decl.fields {
        let Some((_, value)) = fields.iter().find(|(name, _)| *name == field.name) else {
            continue;
        };
        if matches!(value, Expr::Null) {
            continue;
        }
        let pattern = if field.type_args.is_empty() {
            field.type_name.clone()
        } else {
            format!("{}<{}>", field.type_name, field.type_args.join(", "))
        };
        let actual = infer_expr(ctx, value, at)?;
        bindings.unify(ctx, &pattern, &format_val_type(&actual))?;
        inferred_fields.insert(field.name.clone(), actual);
    }
    bindings.finish(&decl.name)
}

fn normalized(ctx: &mut MethodTypes<'_>, ty: &str) -> Result<String, Diagnostic> {
    concrete_type(ctx.extra_structs, &ctx.di.structs, ty, &mut HashSet::new())
}

fn result_type(ctx: &mut MethodTypes<'_>, name: &str) -> Result<ValType, Diagnostic> {
    if name == "void" {
        return Ok(ValType::Void);
    }
    let name = normalized(ctx, name)?;
    if let Some((base, args)) = split_angle_type(&name) {
        return match base.as_str() {
            "List" => Ok(ValType::ListInstance {
                element_type: args[0].clone(),
                anon_element: None,
            }),
            "Map" => Ok(ValType::MapInstance {
                key_type: args[0].clone(),
                value_type: args[1].clone(),
            }),
            "Ref" | "MutRef" => super::types::resolve_type_ref(
                ctx.di,
                &crate::ast::TypeRef {
                    name: base,
                    type_args: args,
                },
            ),
            _ => super::array::sequence_type(&base, &args),
        };
    }
    Ok(super::types::primitive_name_to_val(&name)
        .unwrap_or_else(|| super::enums::named(ctx.di, &name)))
}

pub(super) fn call(
    ctx: &mut MethodTypes<'_>,
    class: &ClassDecl,
    expr: &Expr,
    at: &str,
) -> Result<Option<ValType>, Diagnostic> {
    let Expr::MethodCall {
        method,
        type_args,
        args,
        span,
        ..
    } = expr
    else {
        unreachable!()
    };
    let Some(m) = class.methods.iter().find(|m| m.name == *method) else {
        return Ok(None);
    };
    if super::applied::is_expression_factory(ctx.di, &class.name, m) {
        return Ok(None);
    }
    let located = |mut d: Diagnostic| {
        if d.line.is_none()
            && let Some(s) = span
        {
            d = d.at(*s);
        }
        d
    };
    if m.type_params.is_empty() {
        return Ok(None);
    }
    let mut bindings = Bindings::new(&m.type_params);
    if !type_args.is_empty() {
        if type_args.len() != m.type_params.len() {
            return Err(located(Diagnostic::new(format!(
                "{method} の型引数は {} 個必要です",
                m.type_params.len()
            ))));
        }
        for (p, t) in m.type_params.iter().zip(type_args) {
            bindings
                .values
                .insert(p.clone(), normalized(ctx, t).map_err(located)?);
        }
    }
    if args.len() != m.params.len() {
        return Err(located(Diagnostic::new(format!(
            "{method} の引数は {} 個必要です",
            m.params.len()
        ))));
    }
    for (p, e) in m.params.iter().zip(args) {
        let got = super::types::method_argument(ctx, e, &p.type_name, at)?;
        bindings
            .unify(ctx, &p.type_name, &format_val_type(&got))
            .map_err(located)?;
    }
    let mut bound = bindings.finish(method).map_err(located)?;
    for t in &mut bound {
        *t = normalized(ctx, t).map_err(located)?;
    }
    let result = m.return_type_name.as_deref().ok_or_else(|| {
        located(Diagnostic::new(
            "ジェネリックメソッドは戻り型を明示してください",
        ))
    })?;
    let ty =
        result_type(ctx, &substitute_type_ref(result, &m.type_params, &bound)?).map_err(located)?;
    if let Some(uses) = ctx.uses.as_deref_mut() {
        let s = span.ok_or_else(|| {
            Diagnostic::new("合成した呼び出しからジェネリックメソッドは使用できません")
        })?;
        uses.calls.insert(
            (s.line, s.column),
            Instance {
                owner: class.name.clone(),
                method: method.clone(),
                args: bound,
            },
        );
    }
    Ok(Some(ty))
}

fn signature_type(di: &ResolvedDi, params: &[String], ty: &str) -> Result<(), Diagnostic> {
    if params.iter().any(|p| p == ty)
        || is_primitive_type(ty)
        || di.structs.get(ty).is_some_and(|s| s.type_params.is_empty())
    {
        return Ok(());
    }
    if let Some((base, args)) = split_angle_type(ty) {
        match (base.as_str(), args.as_slice()) {
            ("NativeHandle", _) => return super::types::native_handle(di, &args).map(|_| ()),
            ("List" | "Ref" | "MutRef" | "Ptr", [_]) => {}
            ("Array", [item, _]) | ("Slice", [item]) => {
                let mut resolved = args.clone();
                // Check the length even if the actual width is not yet known.
                if params.contains(item) {
                    resolved[0] = "u8".into();
                }
                return super::array::sequence_type(&base, &resolved).map(|_| ());
            }
            ("Map", [key, _]) if key == "string" => {}
            _ if di
                .structs
                .get(&base)
                .is_some_and(|d| d.type_params.len() == args.len()) => {}
            _ => return Err(Diagnostic::new(format!("型引数が不正です: {ty}"))),
        }
        for arg in args {
            signature_type(di, params, &arg)?;
        }
        return Ok(());
    }
    Err(Diagnostic::new(format!("未知の型です: {ty}")))
}

pub(super) fn validate(
    di: &ResolvedDi,
    class: &ClassDecl,
    m: &MethodDecl,
) -> Result<(), Diagnostic> {
    if class.kind != DeclKind::Class
        || !class.type_params.is_empty()
        || (!m.decorators.is_empty()
            && !di
                .decorator_artifacts
                .method_hooks
                .contains_key(&(class.name.clone(), m.name.clone())))
        || m.params.iter().any(|p| p.is_variadic)
        || (class.name == di.entry_class && m.name == di.entry_method)
    {
        return Err(Diagnostic::new(
            "ジェネリックメソッドは通常の class の固定引数メソッドでのみ使用できます",
        ));
    }
    let mut seen = HashSet::new();
    for p in &m.type_params {
        if !seen.insert(p)
            || is_primitive_type(p)
            || matches!(
                p.as_str(),
                "Array"
                    | "Slice"
                    | "Ref"
                    | "MutRef"
                    | "Ptr"
                    | "Map"
                    | "List"
                    | "void"
                    | "native"
                    | "Error"
            )
        {
            return Err(Diagnostic::new(format!(
                "型パラメータ {p} は重複しているか予約された型名です"
            )));
        }
    }
    let ret = m
        .return_type_name
        .as_deref()
        .ok_or_else(|| Diagnostic::new("ジェネリックメソッドは戻り型を明示してください"))?;
    if ret.starts_with("Slice<") {
        return Err(Diagnostic::new("借用した Slice は返せません"));
    }
    if ret != "void" {
        signature_type(di, &m.type_params, ret)?;
    }
    seen.clear();
    for p in &m.params {
        if !seen.insert(&p.name) {
            return Err(Diagnostic::new(format!(
                "引数名 {} が重複しています",
                p.name
            )));
        }
        signature_type(di, &m.type_params, &p.type_name)?;
    }
    Ok(())
}

pub(super) fn prepare(
    m: &mut MethodDecl,
    structs: &mut HashMap<String, StructDecl>,
) -> Result<(), Diagnostic> {
    rewrite::prepare(m, &[], &[], structs)
}
