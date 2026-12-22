use super::arguments::resolve_method_param_type;
use super::fields::resolve_field_inner;
use super::{
    Diagnostic, HashMap, LIST_BUILTIN, MAP_BUILTIN, ResolvedDi, StructField, TypeRef, ValType,
    primitive_name_to_val,
};

pub fn view_field_type(di: &ResolvedDi, f: &StructField) -> Result<ValType, Diagnostic> {
    let t = resolve_type_ref(
        di,
        &TypeRef {
            name: f.type_name.clone(),
            type_args: f.type_args.clone(),
        },
    )?;
    if f.nullable
        || !matches!(
            t,
            ValType::Ref(_)
                | ValType::Slice(_)
                | ValType::Bool
                | ValType::Int
                | ValType::Number(_)
                | ValType::Double
        )
    {
        return Err(Diagnostic::new(
            "view には Ref・Slice・数値・boolean だけを保持できます",
        ));
    }
    Ok(t)
}
pub(super) fn resolve_named_type(di: &ResolvedDi, type_name: &str) -> Result<ValType, Diagnostic> {
    if di.views.contains_key(type_name) {
        return Ok(ValType::View(type_name.into()));
    }
    if let Some(v) = primitive_name_to_val(type_name) {
        if v != ValType::Native {
            return Ok(v);
        }
    }
    if di
        .structs
        .get(type_name)
        .is_some_and(|s| s.type_params.is_empty())
    {
        return Ok(crate::sem::enums::named(di, type_name));
    }
    if crate::sem::object::runtime_object(di, type_name).is_some() {
        return Ok(ValType::Object(type_name.to_string()));
    }
    Err(Diagnostic::new(format!("未知の型です: {type_name}")))
}

pub(super) fn resolve_method_return_type(
    di: &ResolvedDi,
    type_name: &str,
) -> Result<ValType, Diagnostic> {
    if let Some((name, type_args)) = split_angle_type(type_name) {
        return resolve_type_ref(di, &TypeRef { name, type_args });
    }
    if di.views.contains_key(type_name) {
        return Err(Diagnostic::new(
            "view は返却できません。所有する struct を返してください",
        ));
    }
    let base = type_name.to_owned();
    if let Some(v) = primitive_name_to_val(&base) {
        return Ok(v);
    }
    if di
        .structs
        .get(&base)
        .is_some_and(|s| s.type_params.is_empty())
    {
        return Ok(crate::sem::enums::named(di, &base));
    }
    if crate::sem::object::runtime_object(di, &base).is_some() {
        return Ok(ValType::Object(base));
    }
    if di.classes.contains_key(&base) {
        return Ok(ValType::ClassInstance(base));
    }
    Err(Diagnostic::new(format!(
        "メソッド戻り型が不正です: {type_name}"
    )))
}

/// `let x: List<UserRow> = …` の注釈型。
pub fn resolve_type_ref(di: &ResolvedDi, tr: &TypeRef) -> Result<ValType, Diagnostic> {
    match tr.name.as_str() {
        "Ref" | "MutRef" | "Ptr" => {
            let [arg] = tr.type_args.as_slice() else {
                return Err(Diagnostic::new("参照には型引数が1個必要です"));
            };
            if tr.name == "Ptr" && arg == "void" {
                return Ok(ValType::Ptr(Box::new(ValType::Void)));
            }
            let inner = resolve_method_param_type(di, arg)?;
            crate::sem::references::reference(&tr.name, inner)
        }
        "Array" | "Slice" => crate::sem::array::sequence_type(&tr.name, &tr.type_args),
        LIST_BUILTIN | MAP_BUILTIN => resolve_field_inner(
            &StructField {
                name: String::new(),
                nullable: false,
                type_name: tr.name.clone(),
                type_args: tr.type_args.clone(),
            },
            di,
            None,
        ),
        _ if !tr.type_args.is_empty() => {
            let decl = di
                .structs
                .get(&tr.name)
                .ok_or_else(|| Diagnostic::new(format!("未知の型 {}", tr.name)))?;
            let name = crate::sem::generics::ensure_monomorph_in_map(
                &mut HashMap::new(),
                &di.structs,
                decl,
                &tr.type_args,
            )?;
            Ok(ValType::Struct(name))
        }
        _ => resolve_named_type(di, &tr.name),
    }
}

/// `List<Row>` の要素 struct 名。それ以外は `None`。
pub fn json_list_element(type_arg: &str) -> Option<String> {
    let (base, args) = split_angle_type(type_arg)?;
    if base == "List" && args.len() == 1 {
        args.into_iter().next()
    } else {
        None
    }
}

pub(crate) fn split_angle_type(type_name: &str) -> Option<(String, Vec<String>)> {
    let (base, inner) = type_name.trim().strip_suffix('>')?.split_once('<')?;
    let mut depth = 0usize;
    let mut quoted = false;
    let mut escaped = false;
    let mut args = Vec::new();
    let mut start = 0;
    for (i, ch) in inner.char_indices() {
        if escaped {
            escaped = false;
        } else if quoted {
            escaped = ch == '\\';
            quoted = ch != '"';
        } else {
            match ch {
                '"' => quoted = true,
                '<' => depth += 1,
                '>' => depth = depth.checked_sub(1)?,
                ',' if depth == 0 => {
                    args.push(inner[start..i].trim().to_owned());
                    start = i + 1;
                }
                _ => {}
            }
        }
    }
    args.push(inner[start..].trim().to_owned());
    if depth != 0 || quoted || base.trim().is_empty() || args.iter().any(String::is_empty) {
        return None;
    }
    Some((base.trim().to_owned(), args))
}
