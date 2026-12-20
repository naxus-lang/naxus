use super::*;

pub(super) fn optional_payload(ty: &ValType) -> &'static str {
    match ty {
        ValType::Number(n) if n.float() => "double",
        ValType::Number(_) => "i64",
        ValType::Int => "i64",
        ValType::Double => "double",
        _ => "i8",
    }
}

pub(super) fn emit_struct_types(out: &mut String, di: &ResolvedDi) -> Result<(), String> {
    let mut names: Vec<_> = di.structs.keys().collect();
    names.sort();
    for name in names {
        let st = di.structs.get(name).expect("validated");
        if !st.type_params.is_empty() {
            continue; // Only monomorphized declarations have a layout.
        }
        out.push_str(&format!("{} = type {{ ", type_symbol(name)));
        let fields = llvm_slots_for_type_name(name, di);
        out.push_str(
            &fields
                .iter()
                .map(ToString::to_string)
                .collect::<Vec<_>>()
                .join(", "),
        );
        out.push_str(" }\n");
    }
    Ok(())
}

pub(super) fn llvm_struct_field_type(type_name: &str) -> &'static str {
    if let Some(n) = Numeric::named(type_name) {
        return numeric::llvm(n);
    }
    match type_name {
        "boolean" => "i8",
        "string" => "ptr",
        _ => "ptr",
    }
}

// Native LLVM fields, including nested values and alignment markers.
pub(super) enum LayoutSlot {
    Scalar(&'static str),
    Array(&'static str, usize),
    Nested(String),
}

impl std::fmt::Display for LayoutSlot {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Scalar(ty) => f.write_str(ty),
            Self::Nested(name) => write!(f, "%{name}"),
            Self::Array(ty, count) => write!(f, "[{count} x {ty}]"),
        }
    }
}

pub(super) fn llvm_slots_for_field(
    f: &naxus_syntax::ast::StructField,
    di: &ResolvedDi,
) -> Vec<LayoutSlot> {
    if f.type_name == "Array" {
        let Ok(ValType::Array { element, len }) = struct_field_decl_type(f, di) else {
            unreachable!("checked array field")
        };
        return vec![LayoutSlot::Array(
            llvm_val_type(&element.ty()),
            len as usize,
        )];
    }
    if f.type_name == "List" || f.type_name == "Map" {
        if f.nullable {
            return vec![LayoutSlot::Scalar("i8"), LayoutSlot::Scalar("ptr")];
        }
        return vec![LayoutSlot::Scalar("ptr")];
    }
    if f.nullable && matches!(f.type_name.as_str(), "string" | "decimal") {
        return vec![LayoutSlot::Scalar("ptr")];
    }
    let mut slots = Vec::new();
    if f.nullable {
        slots.push(LayoutSlot::Scalar("i8"));
    }
    if di
        .structs
        .get(&f.type_name)
        .is_some_and(StructDecl::tag_only)
    {
        slots.push(LayoutSlot::Scalar("i64"));
    } else if di.structs.contains_key(&f.type_name) {
        slots.push(LayoutSlot::Nested(f.type_name.clone()));
    } else {
        slots.push(LayoutSlot::Scalar(llvm_struct_field_type(&f.type_name)));
    }
    slots
}

pub(super) fn use_block_copy(name: &str, di: &ResolvedDi) -> bool {
    let st = &di.structs[name];
    !st.tag_only()
        && (st.is_enum()
            || st.fields.iter().any(|f| {
                f.type_name == "Array"
                    || di.structs.get(&f.type_name).is_some_and(|s| !s.tag_only())
            }))
}

pub(super) fn llvm_slots_for_type_name(name: &str, di: &ResolvedDi) -> Vec<LayoutSlot> {
    let st = &di.structs[name];
    if st.is_enum() {
        return enums::layout(st, di);
    }
    let mut slots: Vec<_> = st
        .fields
        .iter()
        .flat_map(|f| llvm_slots_for_field(f, di))
        .collect();
    if let Some(layout) = di.layouts.get(name) {
        if layout.needs_byte {
            slots.push(LayoutSlot::Scalar("i8"))
        }
        // A zero-length array contributes alignment and tail padding, no data.
        // Append it so all declared field indices stay unchanged.
        let base = st.application.as_ref().map_or(&st.name, |app| &app.name);
        if let Some(a) = di
            .decorator_artifacts
            .layouts
            .get(base)
            .and_then(|o| o.align)
        {
            slots.push(LayoutSlot::Array(
                match a {
                    1 => "i8",
                    2 => "i16",
                    4 => "i32",
                    8 => "i64",
                    16 => "<2 x i64>",
                    32 => "<4 x i64>",
                    64 => "<8 x i64>",
                    _ => unreachable!(),
                },
                0,
            ))
        }
    }
    slots
}

pub(super) fn struct_field_val_type(
    di: &ResolvedDi,
    struct_name: &str,
    field: &str,
) -> Result<ValType, String> {
    let st = di
        .structs
        .get(struct_name)
        .ok_or_else(|| format!("struct が見つかりません: {struct_name}"))?;
    let f = st
        .fields
        .iter()
        .find(|f| f.name == field)
        .ok_or_else(|| format!("未知のフィールドです: {field}"))?;
    struct_field_decl_type(f, di).map_err(|d| d.to_string())
}

pub(super) fn llvm_field_begin_index(
    decl: &StructDecl,
    field: &str,
    di: &ResolvedDi,
) -> Result<u32, String> {
    let mut idx = 0u32;
    for f in &decl.fields {
        if f.name == field {
            return Ok(idx);
        }
        idx += llvm_slots_for_field(f, di).len() as u32;
    }
    Err(format!("未知のフィールドです: {field}"))
}

pub(super) fn struct_field_index(
    decl: &StructDecl,
    field: &str,
    di: &ResolvedDi,
) -> Result<u32, String> {
    llvm_field_begin_index(decl, field, di)
}

pub(super) fn emit_class_types(out: &mut String, di: &ResolvedDi) -> Result<(), String> {
    for name in emitted_providers(di) {
        let class = di.classes.get(name).expect("validated");
        let mut fields: Vec<_> = class
            .instance_fields
            .iter()
            .map(|f| {
                if f.type_name == "int" {
                    "i64"
                } else if f.type_name == "double" {
                    "double"
                } else {
                    "ptr"
                }
            })
            .chain(std::iter::repeat_n("ptr", class.ctor_params.len()))
            .collect();
        if name == APP_SCOPE && !di.scope_providers.is_empty() {
            if !fields.is_empty() {
                return Err("withScope の AppScope はフィールドを持てません".to_string());
            }
            fields.push("ptr"); // このアプリの共有インスタンス表。ソースからは見えない。
        }
        if fields.is_empty() {
            out.push_str(&format!("{0} = type {{ }}\n", type_symbol(name)));
        } else {
            let fields = fields.join(", ");
            out.push_str(&format!("{} = type {{ {fields} }}\n", type_symbol(name)));
        }
    }
    if program_needs_map_opaque(di) {
        out.push_str("%Map = type { }\n");
    }
    Ok(())
}

pub(super) fn program_needs_map_opaque(di: &ResolvedDi) -> bool {
    if emitted_providers(di).any(|n| n == "Map") {
        return false;
    }
    if di.classes.contains_key("Map") {
        return true;
    }
    for st in di.structs.values() {
        for f in &st.fields {
            if f.type_name == "Map" {
                return true;
            }
        }
    }
    false
}

pub(super) fn list_element_type_name(ty: &ValType) -> Option<String> {
    match ty {
        ValType::ListInstance { element_type, .. } => Some(element_type.clone()),
        ValType::Nullable(inner) => list_element_type_name(inner.as_ref()),
        _ => None,
    }
}

pub(super) fn map_value_type_name(ty: &ValType) -> Option<String> {
    match ty {
        ValType::MapInstance { value_type, .. } => Some(value_type.clone()),
        ValType::Nullable(inner) => map_value_type_name(inner.as_ref()),
        _ => None,
    }
}

pub(super) fn class_field_val_type(ty: &str) -> ValType {
    if let Some(tag) = naxus_syntax::c_handle_slot(ty) {
        return ValType::Nullable(Box::new(ValType::NativeHandle(tag.into())));
    }
    match ty {
        "double" => ValType::Double,
        "int" => ValType::Int,
        "native" => ValType::Native,
        _ => ValType::ClassInstance(ty.to_string()),
    }
}

pub(super) fn llvm_val_type(ty: &ValType) -> &'static str {
    match ty {
        ValType::Double => "double",
        ValType::Number(n) => numeric::llvm(*n),
        ValType::Tag(_) | ValType::Int => "i64",
        ValType::Bool => "i8",
        ValType::String
        | ValType::Decimal
        | ValType::Error
        | ValType::Native
        | ValType::CStr
        | ValType::CBytes
        | ValType::CStrArray
        | ValType::NativeHandle(_)
        | ValType::ClassInstance(_)
        | ValType::Object(_)
        | ValType::MapInstance { .. }
        | ValType::ListInstance { .. }
        | ValType::PgConnectionInstance => "ptr",
        ValType::View(_)
        | ValType::Ref(_)
        | ValType::MutRef(_)
        | ValType::Ptr(_)
        | ValType::Struct(_)
        | ValType::Array { .. } => "ptr",
        ValType::Slice(_) => "{ ptr, i64 }",
        ValType::Nullable(inner)
            if matches!(inner.as_ref(), ValType::String | ValType::Decimal) =>
        {
            "ptr"
        }
        ValType::Nullable(_) => "i8",
        ValType::AnonStruct(_) => "ptr",
        ValType::Void => "void",
    }
}
