//! Map / List の読み書き。添字に続くフィールドの参照では
//! 行全体を複製せず、読んだフィールドだけを複製する。
use super::{FunctionEmitter, ValType, type_symbol};
use naxus_syntax::{Numeric, ast::Expr};

// The collection ABI has one integer slot and one floating-point slot.
// Convert only at the boundary so expressions retain their declared width.
pub(super) fn storage_type(name: &str) -> &str {
    if name == "decimal" {
        return "string";
    }
    match Numeric::named(name) {
        Some(n) if n.float() => "double",
        Some(_) => "int",
        None => name,
    }
}

fn pack(emit: &mut FunctionEmitter, val: &str, ty: &str) -> String {
    match Numeric::named(ty) {
        Some(n) => emit.convert_number(val, n, Numeric::named(storage_type(ty)).unwrap()),
        None => val.to_string(),
    }
}

fn unpack(
    emit: &mut FunctionEmitter,
    (v, t): (String, ValType),
    name: &str,
) -> Result<(String, ValType), String> {
    if name == "decimal" {
        return Ok((
            v,
            if matches!(t, ValType::Nullable(_)) {
                ValType::Nullable(Box::new(ValType::Decimal))
            } else {
                ValType::Decimal
            },
        ));
    }
    if let Some(n) = Numeric::named(name) {
        if matches!(t, ValType::Nullable(_)) {
            // Nullable slots are converted on access, after the null check.
            return Ok((v, ValType::Nullable(Box::new(n.ty()))));
        }
        return Ok((
            emit.convert_number(&v, Numeric::named(storage_type(name)).unwrap(), n),
            n.ty(),
        ));
    }
    Ok((v, t))
}

pub(super) fn emit_list_index(
    emit: &mut FunctionEmitter,
    object: &Expr,
    index: &Expr,
) -> Result<(String, ValType), String> {
    let (list, list_ty) = emit.emit_expr(object)?;
    let list_ty = match list_ty {
        ValType::Ref(t) | ValType::MutRef(t) => *t,
        ValType::Nullable(inner)
            if matches!(
                inner.as_ref(),
                ValType::ListInstance { .. } | ValType::MapInstance { .. }
            ) =>
        {
            *inner
        }
        other => other,
    };
    let (idx, _) = emit.emit_expr(index)?;
    match list_ty {
        ValType::Array { .. } | ValType::Slice(_) => {
            let (ptr, ty) = emit.checked_element(&list, &list_ty, &idx)?;
            Ok((emit.load_local(&ptr, &ty), ty))
        }
        ValType::ListInstance { element_type, .. } => {
            let storage = storage_type(&element_type);
            let elem = element_val(storage)?;
            let len = list_len(emit, &list, &element_type);
            trap_unless_in_range(emit, &idx, &len);
            {
                let value = load_list_copy(emit, &list, &idx, storage, &elem)?;
                unpack(emit, value, &element_type)
            }
        }
        ValType::MapInstance { value_type, .. } => {
            let storage = storage_type(&value_type);
            let elem = element_val(storage)?;
            {
                let value = load_map_copy(emit, &list, &idx, storage, &elem, true)?;
                unpack(emit, value, &value_type)
            }
        }
        _ => Err("添字 `[]` は Array、Slice、List、Map で使えます".to_string()),
    }
}

pub(super) fn emit_index_assign(
    emit: &mut FunctionEmitter,
    object: &Expr,
    index: &Expr,
    value: &Expr,
) -> Result<(), String> {
    let (coll, coll_ty) = emit.emit_expr(object)?;
    let (idx, _) = emit.emit_expr(index)?;
    let coll_ty = match coll_ty {
        ValType::MutRef(t) => *t,
        t => t,
    };
    if matches!(coll_ty, ValType::Array { .. }) {
        let (ptr, ty) = emit.checked_element(&coll, &coll_ty, &idx)?;
        let (val, _) = emit.emit_expr(value)?;
        return emit.store_val(&ptr, ty, &val);
    }
    let (val, _) = emit.emit_expr(value)?;
    match coll_ty {
        ValType::ListInstance { element_type, .. } => {
            let len = list_len(emit, &coll, &element_type);
            trap_unless_in_range(emit, &idx, &len);
            store_list(emit, &coll, &idx, &val, &element_type)
        }
        ValType::MapInstance { value_type, .. } => store_map(emit, &coll, &idx, &val, &value_type),
        _ => Err("添字への代入は Array、List、Map で使えます".to_string()),
    }
}

pub(super) fn try_indexed_field(
    emit: &mut FunctionEmitter,
    object: &Expr,
    index: &Expr,
    field: &str,
) -> Result<(String, ValType), String> {
    let (coll, coll_ty) = emit.emit_expr(object)?;
    let (idx, _) = emit.emit_expr(index)?;
    let coll_ty = match coll_ty {
        ValType::Ref(t) | ValType::MutRef(t) => *t,
        t => t,
    };
    let (element, struct_name) = match coll_ty {
        ValType::ListInstance { element_type, .. } => {
            let len = list_len(emit, &coll, &element_type);
            trap_unless_in_range(emit, &idx, &len);
            (
                list_element_ptr(emit, &coll, &idx, &element_type)?,
                element_type,
            )
        }
        ValType::MapInstance { value_type, .. } => {
            let ptr = map_struct_ptr(emit, &coll, &idx);
            trap_if_null(emit, &ptr);
            (ptr, value_type)
        }
        _ => return Err("添字 `[]` は Array、Slice、List、Map で使えます".to_string()),
    };
    let (loaded, ty) = emit.emit_struct_field_load(&struct_name, &element, field)?;
    if matches!(ty, ValType::String | ValType::Decimal) {
        let dup = emit.fresh_tmp();
        emit.emit_line(format!(
            "  {dup} = call ptr @naxus_string_dup(ptr {loaded})"
        ));
        emit.own_temp(&dup, &ValType::String);
        return Ok((dup, ty));
    }
    // A mutation of the source collection can immediately release this row.
    // Keep an independent value even for a nested field.
    let copy = match &ty {
        ValType::Array { element, len } => {
            // The next argument may remove the row before the callee reads it.
            let dst = emit.array_destination(*element, *len);
            emit.copy_array(&dst, &loaded, *element, *len);
            return Ok((dst, ty));
        }
        ValType::Struct(name) => copy_struct(emit, name, &loaded)?,
        ValType::MapInstance {
            value_type: elem, ..
        }
        | ValType::ListInstance {
            element_type: elem, ..
        } => {
            let copy = emit.fresh_tmp();
            let kind = if matches!(ty, ValType::MapInstance { .. }) {
                "map".into()
            } else {
                format!("list_{}", super::cleanup::list_suffix(elem))
            };
            let callback = if is_struct(elem) {
                format!("@nx.clone.{elem}")
            } else {
                "null".into()
            };
            emit.emit_line(format!(
                "  {copy} = call ptr @naxus_{kind}_clone(ptr {loaded}, ptr {callback})"
            ));
            copy
        }
        _ => return Ok((loaded, ty)),
    };
    emit.own_temp(&copy, &ty);
    Ok((copy, ty))
}

pub(super) fn emit_map_method(
    emit: &mut FunctionEmitter,
    recv: &str,
    method: &str,
    args: &[Expr],
    value_type: &str,
) -> Result<(String, ValType), String> {
    let storage = storage_type(value_type);
    let elem = element_val(storage)?;
    match method {
        "size" => {
            let tmp = emit.fresh_tmp();
            emit.emit_line(format!("  {tmp} = call i64 @naxus_map_size(ptr {recv})"));
            Ok((tmp, ValType::Int))
        }
        "has" => {
            let (key, _) = emit.emit_expr(&args[0])?;
            let raw = emit.fresh_tmp();
            let tmp = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {raw} = call i32 @naxus_map_has(ptr {recv}, ptr {key})"
            ));
            emit.emit_line(format!("  {tmp} = trunc i32 {raw} to i8"));
            Ok((tmp, ValType::Bool))
        }
        "set" => {
            let (key, _) = emit.emit_expr(&args[0])?;
            let (val, _) = emit.emit_expr(&args[1])?;
            store_map(emit, recv, &key, &val, value_type)?;
            Ok(("0".into(), ValType::Void))
        }
        "get" => {
            let (key, _) = emit.emit_expr(&args[0])?;
            {
                let value = load_map_copy(emit, recv, &key, storage, &elem, false)?;
                unpack(emit, value, value_type)
            }
        }
        "delete" => {
            let value = take_map(emit, recv, args, storage, &elem)?;
            unpack(emit, value, value_type)
        }
        _ => Err(format!("Map にメソッド {method} はありません")),
    }
}

pub(super) fn emit_list_method(
    emit: &mut FunctionEmitter,
    recv: &str,
    method: &str,
    args: &[Expr],
    element_type: &str,
) -> Result<(String, ValType), String> {
    let storage = storage_type(element_type);
    let elem = element_val(storage)?;
    match method {
        "reserve" => {
            let count = emit.emit_expr(&args[0])?.0;
            let status = emit.fresh_tmp();
            let ok = emit.fresh_tmp();
            let valid = emit.fresh_tmp();
            emit.emit_line(format!("  {valid} = icmp sge i64 {count}, 0"));
            emit.branch_failure(valid, 8)?;
            let suffix = super::cleanup::list_suffix(element_type);
            let extra = if suffix == "ptr" {
                let di = emit.di.unwrap();
                let l = &di.layouts[element_type];
                let stride = if di.ownership.needs_drop(element_type) {
                    0
                } else {
                    l.size
                };
                format!(", i64 {stride}, i64 {}", l.align)
            } else {
                String::new()
            };
            emit.emit_line(format!(
                "  {status} = call i32 @naxus_list_{suffix}_reserve(ptr {recv}, i64 {count}{extra})"
            ));
            let fits = emit.fresh_tmp();
            emit.emit_line(format!("  {fits} = icmp sge i32 {status}, 0"));
            emit.branch_failure(fits, 8)?;
            emit.emit_line(format!("  {ok} = icmp ne i32 {status}, 0"));
            emit.allocation_result(ok)?;
            Ok(("0".into(), ValType::Void))
        }
        "length" => Ok((list_len(emit, recv, element_type), ValType::Int)),
        "add" => {
            let (val, ty) = emit.emit_expr(&args[0])?;
            let fresh = matches!(&args[0], Expr::New { region: None, .. })
                && matches!(ty, ValType::Struct(ref name) if name == element_type);
            add_list(emit, recv, &val, element_type, fresh)?;
            Ok(("0".into(), ValType::Void))
        }
        "remove" => {
            let (val, _) = emit.emit_expr(&args[0])?;
            Ok((
                remove_list(emit, recv, &val, element_type, &elem)?,
                ValType::Bool,
            ))
        }
        "pop" => {
            let value = pop_list(emit, recv, storage, &elem)?;
            unpack(emit, value, element_type)
        }
        "at" => {
            let (idx, _) = emit.emit_expr(&args[0])?;
            {
                let value = at_list(emit, recv, &idx, storage, &elem)?;
                unpack(emit, value, element_type)
            }
        }
        _ => Err(format!("List にメソッド {method} はありません")),
    }
}

pub(super) fn emit_new_map(
    emit: &mut FunctionEmitter,
    key_type: String,
    value_type: String,
    entries: &[(Expr, Expr)],
    arena: Option<String>,
) -> Result<(String, ValType), String> {
    let ptr = emit.fresh_tmp();
    if let Some(arena) = arena {
        let drop = drop_fn(emit, &value_type);
        emit.emit_line(format!(
            "  {ptr} = call ptr @naxus_map_in(ptr {arena}, ptr {drop})"
        ));
    } else if is_struct(&value_type) {
        let drop = drop_fn(emit, &value_type);
        emit.emit_line(format!(
            "  {ptr} = call ptr @naxus_map_new_with_drop(ptr {drop})"
        ));
    } else {
        emit.emit_line(format!("  {ptr} = call ptr @naxus_map_new()"));
    }
    emit.require_allocation(&ptr)?;
    emit.own_temp(
        &ptr,
        &ValType::MapInstance {
            key_type: key_type.clone(),
            value_type: value_type.clone(),
        },
    );
    for (key, value) in entries {
        let (k, _) = emit.emit_expr(key)?;
        let (v, _) = emit_map_init_value(emit, &value_type, value)?;
        store_map(emit, &ptr, &k, &v, &value_type)?;
    }
    Ok((
        ptr,
        ValType::MapInstance {
            key_type,
            value_type,
        },
    ))
}

fn emit_map_init_value(
    emit: &mut FunctionEmitter,
    value_type: &str,
    expr: &Expr,
) -> Result<(String, ValType), String> {
    match expr {
        Expr::New {
            type_name,
            struct_fields,
            entries,
            type_args,
            ..
        } if entries.is_empty() && type_args.is_empty() && is_struct(value_type) => {
            emit.emit_struct_lit(type_name, struct_fields)
        }
        Expr::AnonStructLit { fields } if is_struct(value_type) => {
            emit.emit_struct_lit(value_type, fields)
        }
        other => emit.emit_expr(other),
    }
}

fn element_val(name: &str) -> Result<ValType, String> {
    Ok(match name {
        "double" => ValType::Double,
        "int" => ValType::Int,
        "boolean" => ValType::Bool,
        "string" => ValType::String,
        other if is_struct(other) => ValType::Struct(other.to_string()),
        _ => return Err(format!("コレクションの要素型 `{name}` は未対応です")),
    })
}

fn is_struct(name: &str) -> bool {
    !matches!(
        storage_type(name),
        "double" | "int" | "boolean" | "string" | "void"
    )
}

pub(super) fn list_len(emit: &mut FunctionEmitter, list: &str, element: &str) -> String {
    let tmp = emit.fresh_tmp();
    let func = match storage_type(element) {
        "string" => "naxus_list_string_len",
        "int" => "naxus_list_int_len",
        "double" => "naxus_list_f64_len",
        "boolean" => "naxus_list_bool_len",
        _ => "naxus_list_ptr_len",
    };
    emit.emit_line(format!("  {tmp} = call i64 @{func}(ptr {list})"));
    tmp
}

fn trap_unless_in_range(emit: &mut FunctionEmitter, index: &str, len: &str) {
    let neg = emit.fresh_tmp();
    let ge = emit.fresh_tmp();
    let ok = emit.fresh_tmp();
    emit.emit_line(format!("  {neg} = icmp slt i64 {index}, 0"));
    emit.emit_line(format!("  {ge} = icmp sge i64 {index}, {len}"));
    emit.emit_line(format!("  {ok} = or i1 {neg}, {ge}"));
    trap_if(emit, &ok);
}

fn trap_if_null(emit: &mut FunctionEmitter, ptr: &str) {
    let nil = emit.fresh_tmp();
    emit.emit_line(format!("  {nil} = icmp eq ptr {ptr}, null"));
    trap_if(emit, &nil);
}

pub(super) fn trap_if(emit: &mut FunctionEmitter, cond: &str) {
    let bad = emit.fresh_label("trap");
    let good = emit.fresh_label("ok");
    emit.emit_line(format!("  br i1 {cond}, label %{bad}, label %{good}"));
    emit.start_block(bad.clone());
    emit.emit_line("  call void @llvm.trap()".into());
    emit.emit_line("  unreachable".into());
    emit.start_block(good.clone());
}

fn load_list_copy(
    emit: &mut FunctionEmitter,
    list: &str,
    index: &str,
    element: &str,
    elem: &ValType,
) -> Result<(String, ValType), String> {
    match element {
        "string" => {
            let raw = emit.fresh_tmp();
            let tmp = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {raw} = call ptr @naxus_list_string_get_cstr(ptr {list}, i64 {index})"
            ));
            emit.emit_line(format!(
                "  {tmp} = call ptr @naxus_string_from_cstr(ptr {raw})"
            ));
            Ok((tmp, ValType::String))
        }
        "int" => {
            let tmp = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {tmp} = call i64 @naxus_list_int_get(ptr {list}, i64 {index})"
            ));
            Ok((tmp, ValType::Int))
        }
        "double" => scalar_get(
            emit,
            "naxus_list_f64_get",
            "double",
            list,
            index,
            ValType::Double,
        ),
        "boolean" => scalar_get(
            emit,
            "naxus_list_bool_get",
            "i8",
            list,
            index,
            ValType::Bool,
        ),
        name => {
            let heap = list_element_ptr(emit, list, index, name)?;
            Ok((copy_struct(emit, name, &heap)?, elem.clone()))
        }
    }
}

pub(super) fn list_element_ptr(
    emit: &mut FunctionEmitter,
    list: &str,
    index: &str,
    element: &str,
) -> Result<String, String> {
    if !is_struct(element) {
        return Err("添字の要素は struct ではありません".to_string());
    }
    let tmp = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {tmp} = call ptr @naxus_list_ptr_get(ptr {list}, i64 {index})"
    ));
    Ok(tmp)
}

fn scalar_get(
    emit: &mut FunctionEmitter,
    func: &str,
    llvm: &str,
    list: &str,
    index: &str,
    ty: ValType,
) -> Result<(String, ValType), String> {
    let slot = emit.fresh_tmp();
    let tmp = emit.fresh_tmp();
    emit.body
        .alloca(format!("  {slot} = alloca {llvm}, align 8"));
    emit.emit_line(format!(
        "  call i32 @{func}(ptr {list}, i64 {index}, ptr {slot})"
    ));
    emit.emit_line(format!("  {tmp} = load {llvm}, ptr {slot}, align 8"));
    Ok((tmp, ty))
}

fn load_map_copy(
    emit: &mut FunctionEmitter,
    map: &str,
    key: &str,
    value_type: &str,
    elem: &ValType,
    trap: bool,
) -> Result<(String, ValType), String> {
    match value_type {
        "string" => {
            let view = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {view} = call ptr @naxus_map_get_string(ptr {map}, ptr {key})"
            ));
            if trap {
                trap_if_null(emit, &view);
                let tmp = emit.fresh_tmp();
                emit.emit_line(format!("  {tmp} = call ptr @naxus_string_dup(ptr {view})"));
                return Ok((tmp, ValType::String));
            }
            optional_string(emit, &view)
        }
        "int" => optional_scalar(
            emit,
            "naxus_map_try_get_int",
            "i64",
            map,
            key,
            ValType::Int,
            trap,
        ),
        "double" => optional_scalar(
            emit,
            "naxus_map_try_get_f64",
            "double",
            map,
            key,
            ValType::Double,
            trap,
        ),
        "boolean" => optional_scalar(
            emit,
            "naxus_map_try_get_bool",
            "i8",
            map,
            key,
            ValType::Bool,
            trap,
        ),
        name => {
            let heap = map_struct_ptr(emit, map, key);
            if trap {
                trap_if_null(emit, &heap);
                return Ok((copy_struct(emit, name, &heap)?, elem.clone()));
            }
            optional_struct(emit, name, &heap)
        }
    }
}

fn map_struct_ptr(emit: &mut FunctionEmitter, map: &str, key: &str) -> String {
    let tmp = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {tmp} = call ptr @naxus_map_get_ptr(ptr {map}, ptr {key})"
    ));
    tmp
}

fn optional_string(emit: &mut FunctionEmitter, view: &str) -> Result<(String, ValType), String> {
    let missing = emit.fresh_label("miss");
    let present = emit.fresh_label("hit");
    let done = emit.fresh_label("opt");
    let is_null = emit.fresh_tmp();
    let dup = emit.fresh_tmp();
    let out = emit.fresh_tmp();
    emit.emit_line(format!("  {is_null} = icmp eq ptr {view}, null"));
    emit.emit_line(format!(
        "  br i1 {is_null}, label %{missing}, label %{present}"
    ));
    emit.start_block(present.clone());
    emit.emit_line(format!("  {dup} = call ptr @naxus_string_dup(ptr {view})"));
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(missing.clone());
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(done.clone());
    emit.emit_line(format!(
        "  {out} = phi ptr [ {dup}, %{present} ], [ null, %{missing} ]"
    ));
    Ok((out, ValType::Nullable(Box::new(ValType::String))))
}

fn optional_scalar(
    emit: &mut FunctionEmitter,
    func: &str,
    llvm: &str,
    map: &str,
    key: &str,
    ty: ValType,
    trap: bool,
) -> Result<(String, ValType), String> {
    let slot = emit.fresh_tmp();
    let flag = emit.fresh_tmp();
    emit.body
        .alloca(format!("  {slot} = alloca {llvm}, align 8"));
    emit.emit_line(format!(
        "  {flag} = call i32 @{func}(ptr {map}, ptr {key}, ptr {slot})"
    ));
    let ok = emit.fresh_tmp();
    emit.emit_line(format!("  {ok} = icmp ne i32 {flag}, 0"));
    if trap {
        let bad = emit.fresh_tmp();
        emit.emit_line(format!("  {bad} = icmp eq i32 {flag}, 0"));
        trap_if(emit, &bad);
        let tmp = emit.fresh_tmp();
        emit.emit_line(format!("  {tmp} = load {llvm}, ptr {slot}, align 8"));
        return Ok((tmp, ty));
    }
    let pair = alloc_optional(emit, llvm);
    let tag = emit.fresh_tmp();
    let present = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {tag} = getelementptr {{ i8, {llvm} }}, ptr {pair}, i32 0, i32 0"
    ));
    emit.emit_line(format!("  {present} = zext i1 {ok} to i8"));
    emit.emit_line(format!("  store i8 {present}, ptr {tag}, align 1"));
    let hit = emit.fresh_label("hit");
    let done = emit.fresh_label("opt");
    emit.emit_line(format!("  br i1 {ok}, label %{hit}, label %{done}"));
    emit.start_block(hit.clone());
    let loaded = emit.fresh_tmp();
    let payload = emit.fresh_tmp();
    emit.emit_line(format!("  {loaded} = load {llvm}, ptr {slot}, align 8"));
    emit.emit_line(format!(
        "  {payload} = getelementptr {{ i8, {llvm} }}, ptr {pair}, i32 0, i32 1"
    ));
    emit.emit_line(format!("  store {llvm} {loaded}, ptr {payload}, align 8"));
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(done.clone());
    Ok((pair, ValType::Nullable(Box::new(ty))))
}

fn alloc_optional(emit: &mut FunctionEmitter, llvm: &str) -> String {
    let pair = emit.fresh_tmp();
    emit.body
        .alloca(format!("  {pair} = alloca {{ i8, {llvm} }}, align 8"));
    pair
}

fn optional_struct(
    emit: &mut FunctionEmitter,
    name: &str,
    heap: &str,
) -> Result<(String, ValType), String> {
    let missing = emit.fresh_label("miss");
    let present = emit.fresh_label("hit");
    let done = emit.fresh_label("opt");
    let is_null = emit.fresh_tmp();
    let out = emit.fresh_tmp();
    emit.emit_line(format!("  {is_null} = icmp eq ptr {heap}, null"));
    emit.emit_line(format!(
        "  br i1 {is_null}, label %{missing}, label %{present}"
    ));
    emit.start_block(present.clone());
    let copied = copy_struct(emit, name, heap)?;
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(missing.clone());
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(done.clone());
    emit.emit_line(format!(
        "  {out} = phi ptr [ {copied}, %{present} ], [ null, %{missing} ]"
    ));
    Ok((
        out,
        ValType::Nullable(Box::new(ValType::Struct(name.into()))),
    ))
}

fn copy_struct(emit: &mut FunctionEmitter, name: &str, src: &str) -> Result<String, String> {
    let dest = emit.struct_destination(name);
    emit.emit_copy_struct_all_fields(&dest, src, name)?;
    Ok(dest)
}

fn move_struct(emit: &mut FunctionEmitter, name: &str, heap: &str) -> Result<String, String> {
    let dest = emit.fresh_tmp();
    let size = struct_size(emit, name);
    emit.body
        .alloca(format!("  {dest} = alloca {}", type_symbol(name)));
    emit.emit_line(format!(
        "  call void @llvm.memcpy.p0.p0.i64(ptr {dest}, ptr {heap}, i64 {size}, i1 false)"
    ));
    emit.emit_line(format!("  call void @free(ptr {heap})"));
    Ok(dest)
}

fn struct_size(emit: &mut FunctionEmitter, name: &str) -> String {
    let end = emit.fresh_tmp();
    let size = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {end} = getelementptr {}, ptr null, i32 1",
        type_symbol(name)
    ));
    emit.emit_line(format!("  {size} = ptrtoint ptr {end} to i64"));
    size
}

fn allocate_row(emit: &mut FunctionEmitter, name: &str) -> Result<(String, String), String> {
    let size = struct_size(emit, name);
    let heap = emit.fresh_tmp();
    let alloc = super::allocate_value(emit.di.unwrap(), name, &size);
    emit.emit_line(format!("  {heap} = call ptr {alloc}"));
    emit.require_allocation(&heap)?;
    Ok((heap, size))
}

fn heap_copy(emit: &mut FunctionEmitter, name: &str, src: &str) -> Result<String, String> {
    let (heap, _) = allocate_row(emit, name)?;
    emit.emit_copy_struct_all_fields(&heap, src, name)?;
    Ok(heap)
}

fn store_map(
    emit: &mut FunctionEmitter,
    map: &str,
    key: &str,
    val: &str,
    value_type: &str,
) -> Result<(), String> {
    let stored = pack(emit, val, value_type);
    let val = stored.as_str();
    let status = emit.fresh_tmp();
    let ok = emit.fresh_tmp();
    match storage_type(value_type) {
        "string" => emit.emit_line(format!(
            "  {status} = call double @naxus_map_set_string(ptr {map}, ptr {key}, ptr {val})"
        )),
        "int" => emit.emit_line(format!(
            "  {status} = call double @naxus_map_set_int(ptr {map}, ptr {key}, i64 {val})"
        )),
        "double" => emit.emit_line(format!(
            "  {status} = call double @naxus_map_set_f64(ptr {map}, ptr {key}, double {val})"
        )),
        "boolean" => emit.emit_line(format!(
            "  {status} = call double @naxus_map_set_bool(ptr {map}, ptr {key}, i8 {val})"
        )),
        name => {
            let heap = heap_copy(emit, name, val)?;
            let old = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {old} = call ptr @naxus_map_set_ptr(ptr {map}, ptr {key}, ptr {heap})"
            ));
            emit.emit_line(format!("  {ok} = icmp ne ptr {old}, {heap}"));
            release_replaced(emit, name, &old);
            return emit.allocation_result(ok);
        }
    }
    emit.emit_line(format!("  {ok} = fcmp oeq double {status}, 0.0"));
    emit.allocation_result(ok)
}

fn release_replaced(emit: &mut FunctionEmitter, name: &str, old: &str) {
    let keep = emit.fresh_label("keep");
    let drop_it = emit.fresh_label("drop");
    let is_null = emit.fresh_tmp();
    emit.emit_line(format!("  {is_null} = icmp eq ptr {old}, null"));
    emit.emit_line(format!(
        "  br i1 {is_null}, label %{keep}, label %{drop_it}"
    ));
    emit.start_block(drop_it.clone());
    if drop_fn_needed(emit, name) {
        emit.emit_line(format!("  call void @naxus_drop_fields_{name}(ptr {old})"));
    }
    emit.emit_line(format!("  call void @free(ptr {old})"));
    emit.emit_line(format!("  br label %{keep}"));
    emit.start_block(keep.clone());
}

fn take_map(
    emit: &mut FunctionEmitter,
    map: &str,
    args: &[Expr],
    value_type: &str,
    elem: &ValType,
) -> Result<(String, ValType), String> {
    let (key, _) = emit.emit_expr(&args[0])?;
    match value_type {
        "string" => {
            let len_slot = emit.fresh_tmp();
            let bytes = emit.fresh_tmp();
            emit.body
                .alloca(format!("  {len_slot} = alloca i64, align 8"));
            emit.emit_line(format!(
                "  {bytes} = call ptr @naxus_map_take_string(ptr {map}, ptr {key}, ptr {len_slot})"
            ));
            string_from_taken(emit, &bytes)
        }
        "int" => take_scalar(emit, "naxus_map_take_int", "i64", map, &key, ValType::Int),
        "double" => take_scalar(
            emit,
            "naxus_map_take_f64",
            "double",
            map,
            &key,
            ValType::Double,
        ),
        "boolean" => take_scalar(emit, "naxus_map_take_bool", "i8", map, &key, ValType::Bool),
        name => {
            let heap = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {heap} = call ptr @naxus_map_take_ptr(ptr {map}, ptr {key})"
            ));
            let missing = emit.fresh_label("miss");
            let present = emit.fresh_label("hit");
            let done = emit.fresh_label("opt");
            let is_null = emit.fresh_tmp();
            let out = emit.fresh_tmp();
            emit.emit_line(format!("  {is_null} = icmp eq ptr {heap}, null"));
            emit.emit_line(format!(
                "  br i1 {is_null}, label %{missing}, label %{present}"
            ));
            emit.start_block(present.clone());
            let moved = move_struct(emit, name, &heap)?;
            emit.emit_line(format!("  br label %{done}"));
            emit.start_block(missing.clone());
            emit.emit_line(format!("  br label %{done}"));
            emit.start_block(done.clone());
            emit.emit_line(format!(
                "  {out} = phi ptr [ {moved}, %{present} ], [ null, %{missing} ]"
            ));
            Ok((out, ValType::Nullable(Box::new(elem.clone()))))
        }
    }
}

fn string_from_taken(emit: &mut FunctionEmitter, bytes: &str) -> Result<(String, ValType), String> {
    let missing = emit.fresh_label("miss");
    let present = emit.fresh_label("hit");
    let done = emit.fresh_label("opt");
    let is_null = emit.fresh_tmp();
    let owned = emit.fresh_tmp();
    let out = emit.fresh_tmp();
    emit.emit_line(format!("  {is_null} = icmp eq ptr {bytes}, null"));
    emit.emit_line(format!(
        "  br i1 {is_null}, label %{missing}, label %{present}"
    ));
    emit.start_block(present.clone());
    emit.emit_line(format!(
        "  {owned} = call ptr @naxus_string_from_cstr(ptr {bytes})"
    ));
    emit.emit_line(format!("  call void @free(ptr {bytes})"));
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(missing.clone());
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(done.clone());
    emit.emit_line(format!(
        "  {out} = phi ptr [ {owned}, %{present} ], [ null, %{missing} ]"
    ));
    Ok((out, ValType::Nullable(Box::new(ValType::String))))
}

fn take_scalar(
    emit: &mut FunctionEmitter,
    func: &str,
    llvm: &str,
    map: &str,
    key: &str,
    ty: ValType,
) -> Result<(String, ValType), String> {
    let slot = emit.fresh_tmp();
    let flag = emit.fresh_tmp();
    emit.body
        .alloca(format!("  {slot} = alloca {llvm}, align 8"));
    emit.emit_line(format!(
        "  {flag} = call i32 @{func}(ptr {map}, ptr {key}, ptr {slot})"
    ));
    let ok = emit.fresh_tmp();
    emit.emit_line(format!("  {ok} = icmp ne i32 {flag}, 0"));
    let pair = alloc_optional(emit, llvm);
    let tag = emit.fresh_tmp();
    let present = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {tag} = getelementptr {{ i8, {llvm} }}, ptr {pair}, i32 0, i32 0"
    ));
    emit.emit_line(format!("  {present} = zext i1 {ok} to i8"));
    emit.emit_line(format!("  store i8 {present}, ptr {tag}, align 1"));
    let hit = emit.fresh_label("hit");
    let done = emit.fresh_label("opt");
    emit.emit_line(format!("  br i1 {ok}, label %{hit}, label %{done}"));
    emit.start_block(hit.clone());
    let loaded = emit.fresh_tmp();
    let payload = emit.fresh_tmp();
    emit.emit_line(format!("  {loaded} = load {llvm}, ptr {slot}, align 8"));
    emit.emit_line(format!(
        "  {payload} = getelementptr {{ i8, {llvm} }}, ptr {pair}, i32 0, i32 1"
    ));
    emit.emit_line(format!("  store {llvm} {loaded}, ptr {payload}, align 8"));
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(done.clone());
    Ok((pair, ValType::Nullable(Box::new(ty))))
}

fn store_list(
    emit: &mut FunctionEmitter,
    list: &str,
    index: &str,
    val: &str,
    element: &str,
) -> Result<(), String> {
    let stored = pack(emit, val, element);
    let val = stored.as_str();
    match storage_type(element) {
        "string" => {
            let status = emit.fresh_tmp();
            let ok = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {status} = call i32 @naxus_list_string_set(ptr {list}, i64 {index}, ptr {val})"
            ));
            emit.emit_line(format!("  {ok} = icmp eq i32 {status}, 0"));
            emit.allocation_result(ok)?;
        }
        "int" => emit.emit_line(format!(
            "  call i32 @naxus_list_int_set(ptr {list}, i64 {index}, i64 {val})"
        )),
        "double" => emit.emit_line(format!(
            "  call i32 @naxus_list_f64_set(ptr {list}, i64 {index}, double {val})"
        )),
        "boolean" => emit.emit_line(format!(
            "  call i32 @naxus_list_bool_set(ptr {list}, i64 {index}, i8 {val})"
        )),
        name => {
            let heap = heap_copy(emit, name, val)?;
            let old = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {old} = call ptr @naxus_list_ptr_replace(ptr {list}, i64 {index}, ptr {heap})"
            ));
            emit.require_allocation(&old)?;
            release_replaced(emit, name, &old);
        }
    }
    Ok(())
}

// Only transfer a fresh row whose owned resources are direct, non-null strings.
// Other layouts and named values retain the existing deep-copy semantics.
fn list_row(
    emit: &mut FunctionEmitter,
    name: &str,
    src: &str,
    fresh: bool,
) -> Result<String, String> {
    use naxus_syntax::ownership::Resource;
    let di = emit.di.expect("checked list");
    let Some(fields) = di.ownership.fields.get(name).filter(|fields| {
        fresh
            && !fields.is_empty()
            && fields.iter().all(|(path, resource)| {
                matches!(resource, Resource::String) && path.len() == 1 && {
                    let field = &di.structs[name].fields[path[0]];
                    field.type_name == "string" && !field.nullable
                }
            })
    }) else {
        return heap_copy(emit, name, src);
    };
    let decl = &di.structs[name];
    for (path, _) in fields {
        let slot = super::llvm_field_begin_index(decl, &decl.fields[path[0]].name, di)?;
        let ptr = emit.struct_field_gep(name, src, slot);
        let value = emit.load_local(&ptr, &ValType::String);
        emit.require_allocation(&value)?;
    }
    // Keep the source registered through allocation failure. After transfer,
    // the normal push failure path drops the heap row and all its fields.
    let (heap, size) = allocate_row(emit, name)?;
    if emit.take_temp(src) {
        emit.emit_line(format!(
            "  call void @llvm.memcpy.p0.p0.i64(ptr {heap}, ptr {src}, i64 {size}, i1 false)"
        ));
    } else {
        emit.emit_copy_struct_all_fields(&heap, src, name)?;
    }
    Ok(heap)
}

fn add_list(
    emit: &mut FunctionEmitter,
    list: &str,
    val: &str,
    element: &str,
    fresh: bool,
) -> Result<(), String> {
    let stored = pack(emit, val, element);
    let val = stored.as_str();
    let status = emit.fresh_tmp();
    let ok = emit.fresh_tmp();
    match storage_type(element) {
        "string" => emit.emit_line(format!(
            "  {status} = call i32 @naxus_list_string_push(ptr {list}, ptr {val})"
        )),
        "int" => emit.emit_line(format!(
            "  {status} = call i32 @naxus_list_int_push(ptr {list}, i64 {val})"
        )),
        "double" => emit.emit_line(format!(
            "  {status} = call i32 @naxus_list_f64_push(ptr {list}, double {val})"
        )),
        "boolean" => emit.emit_line(format!(
            "  {status} = call i32 @naxus_list_bool_push(ptr {list}, i8 {val})"
        )),
        name if emit
            .di
            .is_some_and(|di| di.ownership.fields.get(name).is_some_and(Vec::is_empty)) =>
        {
            let size = struct_size(emit, name);
            let align = emit.di.unwrap().layouts[name].align;
            emit.emit_line(format!(
                "  {status} = call i32 @naxus_list_value_push(ptr {list}, ptr {val}, i64 {size}, i64 {align})"
            ));
        }
        name => {
            let heap = list_row(emit, name, val, fresh)?;
            emit.emit_line(format!(
                "  {status} = call i32 @naxus_list_ptr_push(ptr {list}, ptr {heap})"
            ));
            emit.emit_line(format!("  {ok} = icmp ne i32 {status}, 0"));
            let failed = emit.fresh_tmp();
            emit.emit_line(format!("  {failed} = select i1 {ok}, ptr null, ptr {heap}"));
            release_replaced(emit, name, &failed);
            return emit.allocation_result(ok);
        }
    }
    emit.emit_line(format!("  {ok} = icmp ne i32 {status}, 0"));
    emit.allocation_result(ok)
}

fn remove_list(
    emit: &mut FunctionEmitter,
    list: &str,
    val: &str,
    element: &str,
    _elem: &ValType,
) -> Result<String, String> {
    let raw = emit.fresh_tmp();
    let stored = pack(emit, val, element);
    let val = stored.as_str();
    match storage_type(element) {
        "string" => emit.emit_line(format!(
            "  {raw} = call i32 @naxus_list_string_remove(ptr {list}, ptr {val})"
        )),
        "int" => emit.emit_line(format!(
            "  {raw} = call i32 @naxus_list_int_remove(ptr {list}, i64 {val})"
        )),
        "double" => emit.emit_line(format!(
            "  {raw} = call i32 @naxus_list_f64_remove(ptr {list}, double {val})"
        )),
        "boolean" => emit.emit_line(format!(
            "  {raw} = call i32 @naxus_list_bool_remove(ptr {list}, i8 {val})"
        )),
        name => return remove_struct(emit, list, val, name),
    };
    let bit = emit.fresh_tmp();
    emit.emit_line(format!("  {bit} = trunc i32 {raw} to i8"));
    Ok(bit)
}

fn remove_struct(
    emit: &mut FunctionEmitter,
    list: &str,
    needle: &str,
    name: &str,
) -> Result<String, String> {
    let len = list_len(emit, list, name);
    let i_slot = emit.fresh_tmp();
    emit.body
        .alloca(format!("  {i_slot} = alloca i64, align 8"));
    emit.emit_line(format!("  store i64 0, ptr {i_slot}, align 8"));
    let head = emit.fresh_label("rm");
    let body = emit.fresh_label("rm.body");
    let next = emit.fresh_label("rm.next");
    let found = emit.fresh_label("rm.found");
    let done = emit.fresh_label("rm.done");
    let yes = emit.fresh_tmp();
    let no = emit.fresh_tmp();
    emit.body.alloca(format!("  {yes} = alloca i8, align 1"));
    emit.emit_line(format!("  store i8 0, ptr {yes}, align 1"));
    emit.emit_line(format!("  br label %{head}"));
    emit.start_block(head.clone());
    let i = emit.fresh_tmp();
    let more = emit.fresh_tmp();
    emit.emit_line(format!("  {i} = load i64, ptr {i_slot}, align 8"));
    emit.emit_line(format!("  {more} = icmp slt i64 {i}, {len}"));
    emit.emit_line(format!("  br i1 {more}, label %{body}, label %{done}"));
    emit.start_block(body.clone());
    let item = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {item} = call ptr @naxus_list_ptr_get(ptr {list}, i64 {i})"
    ));
    let eq = struct_eq(emit, name, needle, &item)?;
    emit.emit_line(format!("  br i1 {eq}, label %{found}, label %{next}"));
    emit.start_block(found.clone());
    let taken = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {taken} = call ptr @naxus_list_ptr_take_at(ptr {list}, i64 {i})"
    ));
    emit.require_allocation(&taken)?;
    release_replaced(emit, name, &taken);
    emit.emit_line(format!("  store i8 1, ptr {yes}, align 1"));
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(next.clone());
    let inc = emit.fresh_tmp();
    emit.emit_line(format!("  {inc} = add i64 {i}, 1"));
    emit.emit_line(format!("  store i64 {inc}, ptr {i_slot}, align 8"));
    emit.emit_line(format!("  br label %{head}"));
    emit.start_block(done.clone());
    emit.emit_line(format!("  {no} = load i8, ptr {yes}, align 1"));
    Ok(no)
}

fn struct_eq(
    emit: &mut FunctionEmitter,
    name: &str,
    left: &str,
    right: &str,
) -> Result<String, String> {
    let di = emit
        .di
        .as_ref()
        .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
    let fields = di
        .structs
        .get(name)
        .ok_or_else(|| format!("struct {name} がありません"))?
        .fields
        .clone();
    let mut acc = emit.fresh_tmp();
    emit.emit_line(format!("  {acc} = icmp eq i32 0, 0"));
    for field in fields {
        let (lv, lt) = emit.emit_struct_field_load(name, left, &field.name)?;
        let (rv, rt) = emit.emit_struct_field_load(name, right, &field.name)?;
        if lt != rt {
            return Err(format!("struct {name} のフィールド比較に失敗しました"));
        }
        let eq = values_eq(emit, &lt, &lv, &rv)?;
        let next = emit.fresh_tmp();
        emit.emit_line(format!("  {next} = and i1 {acc}, {eq}"));
        acc = next;
    }
    Ok(acc)
}

fn values_eq(
    emit: &mut FunctionEmitter,
    ty: &ValType,
    left: &str,
    right: &str,
) -> Result<String, String> {
    let tmp = emit.fresh_tmp();
    match ty {
        ValType::Number(n) => {
            let op = if n.float() { "fcmp oeq" } else { "icmp eq" };
            emit.emit_line(format!(
                "  {tmp} = {op} {} {left}, {right}",
                super::numeric::llvm(*n)
            ));
        }
        ValType::Int => emit.emit_line(format!("  {tmp} = icmp eq i64 {left}, {right}")),
        ValType::Bool => emit.emit_line(format!("  {tmp} = icmp eq i8 {left}, {right}")),
        ValType::Double => emit.emit_line(format!("  {tmp} = fcmp oeq double {left}, {right}")),
        ValType::String | ValType::Decimal => {
            let raw = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {raw} = call double @naxus_string_eq(ptr {left}, ptr {right})"
            ));
            emit.emit_line(format!("  {tmp} = fcmp oeq double {raw}, 1.0"));
        }
        ValType::Struct(name) => return struct_eq(emit, name, left, right),
        _ => emit.emit_line(format!("  {tmp} = icmp eq ptr {left}, {right}")),
    }
    Ok(tmp)
}

fn pop_list(
    emit: &mut FunctionEmitter,
    list: &str,
    element: &str,
    elem: &ValType,
) -> Result<(String, ValType), String> {
    if !matches!(element, "int" | "double" | "boolean") {
        let len = list_len(emit, list, element);
        trap_unless_in_range(emit, "0", &len);
    }
    match element {
        "string" => {
            let tmp = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {tmp} = call ptr @naxus_list_string_pop(ptr {list})"
            ));
            emit.require_allocation(&tmp)?;
            Ok((tmp, ValType::String))
        }
        "int" => pop_scalar(emit, "naxus_list_int_pop", "i64", list, ValType::Int),
        "double" => pop_scalar(emit, "naxus_list_f64_pop", "double", list, ValType::Double),
        "boolean" => pop_scalar(emit, "naxus_list_bool_pop", "i8", list, ValType::Bool),
        name => {
            let heap = emit.fresh_tmp();
            emit.emit_line(format!(
                "  {heap} = call ptr @naxus_list_ptr_pop(ptr {list})"
            ));
            emit.require_allocation(&heap)?;
            Ok((move_struct(emit, name, &heap)?, elem.clone()))
        }
    }
}

fn pop_scalar(
    emit: &mut FunctionEmitter,
    func: &str,
    llvm: &str,
    list: &str,
    ty: ValType,
) -> Result<(String, ValType), String> {
    let slot = emit.fresh_tmp();
    let flag = emit.fresh_tmp();
    emit.body
        .alloca(format!("  {slot} = alloca {llvm}, align 8"));
    emit.emit_line(format!(
        "  {flag} = call i32 @{func}(ptr {list}, ptr {slot})"
    ));
    let empty = emit.fresh_tmp();
    emit.emit_line(format!("  {empty} = icmp eq i32 {flag}, 0"));
    trap_if(emit, &empty);
    let tmp = emit.fresh_tmp();
    emit.emit_line(format!("  {tmp} = load {llvm}, ptr {slot}, align 8"));
    Ok((tmp, ty))
}

fn at_list(
    emit: &mut FunctionEmitter,
    list: &str,
    index: &str,
    element: &str,
    elem: &ValType,
) -> Result<(String, ValType), String> {
    let len = list_len(emit, list, element);
    let neg = emit.fresh_tmp();
    let from_end = emit.fresh_tmp();
    let resolved = emit.fresh_tmp();
    emit.emit_line(format!("  {neg} = icmp slt i64 {index}, 0"));
    emit.emit_line(format!("  {from_end} = add i64 {len}, {index}"));
    emit.emit_line(format!(
        "  {resolved} = select i1 {neg}, i64 {from_end}, i64 {index}"
    ));
    let ge = emit.fresh_tmp();
    let lt = emit.fresh_tmp();
    let ok = emit.fresh_tmp();
    emit.emit_line(format!("  {ge} = icmp sge i64 {resolved}, 0"));
    emit.emit_line(format!("  {lt} = icmp slt i64 {resolved}, {len}"));
    emit.emit_line(format!("  {ok} = and i1 {ge}, {lt}"));
    match element {
        "string" => at_string(emit, list, &resolved, &ok),
        "int" => at_int(emit, list, &resolved, &ok),
        "double" => at_scalar(
            emit,
            "naxus_list_f64_get",
            "double",
            list,
            &resolved,
            &ok,
            ValType::Double,
        ),
        "boolean" => at_scalar(
            emit,
            "naxus_list_bool_get",
            "i8",
            list,
            &resolved,
            &ok,
            ValType::Bool,
        ),
        name => at_struct(emit, list, &resolved, &ok, name, elem),
    }
}

fn at_string(
    emit: &mut FunctionEmitter,
    list: &str,
    index: &str,
    ok: &str,
) -> Result<(String, ValType), String> {
    let hit = emit.fresh_label("hit");
    let miss = emit.fresh_label("miss");
    let done = emit.fresh_label("opt");
    let raw = emit.fresh_tmp();
    let dup = emit.fresh_tmp();
    let out = emit.fresh_tmp();
    emit.emit_line(format!("  br i1 {ok}, label %{hit}, label %{miss}"));
    emit.start_block(hit.clone());
    emit.emit_line(format!(
        "  {raw} = call ptr @naxus_list_string_get_cstr(ptr {list}, i64 {index})"
    ));
    emit.emit_line(format!(
        "  {dup} = call ptr @naxus_string_from_cstr(ptr {raw})"
    ));
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(miss.clone());
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(done.clone());
    emit.emit_line(format!(
        "  {out} = phi ptr [ {dup}, %{hit} ], [ null, %{miss} ]"
    ));
    Ok((out, ValType::Nullable(Box::new(ValType::String))))
}

fn at_int(
    emit: &mut FunctionEmitter,
    list: &str,
    index: &str,
    ok: &str,
) -> Result<(String, ValType), String> {
    let pair = alloc_optional(emit, "i64");
    let hit = emit.fresh_label("hit");
    let done = emit.fresh_label("opt");
    let tag = emit.fresh_tmp();
    let present = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {tag} = getelementptr {{ i8, i64 }}, ptr {pair}, i32 0, i32 0"
    ));
    emit.emit_line(format!("  {present} = zext i1 {ok} to i8"));
    emit.emit_line(format!("  store i8 {present}, ptr {tag}, align 1"));
    emit.emit_line(format!("  br i1 {ok}, label %{hit}, label %{done}"));
    emit.start_block(hit.clone());
    let loaded = emit.fresh_tmp();
    let payload = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {loaded} = call i64 @naxus_list_int_get(ptr {list}, i64 {index})"
    ));
    emit.emit_line(format!(
        "  {payload} = getelementptr {{ i8, i64 }}, ptr {pair}, i32 0, i32 1"
    ));
    emit.emit_line(format!("  store i64 {loaded}, ptr {payload}, align 8"));
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(done.clone());
    Ok((pair, ValType::Nullable(Box::new(ValType::Int))))
}

fn at_scalar(
    emit: &mut FunctionEmitter,
    func: &str,
    llvm: &str,
    list: &str,
    index: &str,
    ok: &str,
    ty: ValType,
) -> Result<(String, ValType), String> {
    let pair = alloc_optional(emit, llvm);
    let hit = emit.fresh_label("hit");
    let done = emit.fresh_label("opt");
    let tag = emit.fresh_tmp();
    let present = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {tag} = getelementptr {{ i8, {llvm} }}, ptr {pair}, i32 0, i32 0"
    ));
    emit.emit_line(format!("  {present} = zext i1 {ok} to i8"));
    emit.emit_line(format!("  store i8 {present}, ptr {tag}, align 1"));
    emit.emit_line(format!("  br i1 {ok}, label %{hit}, label %{done}"));
    emit.start_block(hit.clone());
    let slot = emit.fresh_tmp();
    let loaded = emit.fresh_tmp();
    let payload = emit.fresh_tmp();
    emit.body
        .alloca(format!("  {slot} = alloca {llvm}, align 8"));
    emit.emit_line(format!(
        "  call i32 @{func}(ptr {list}, i64 {index}, ptr {slot})"
    ));
    emit.emit_line(format!("  {loaded} = load {llvm}, ptr {slot}, align 8"));
    emit.emit_line(format!(
        "  {payload} = getelementptr {{ i8, {llvm} }}, ptr {pair}, i32 0, i32 1"
    ));
    emit.emit_line(format!("  store {llvm} {loaded}, ptr {payload}, align 8"));
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(done.clone());
    Ok((pair, ValType::Nullable(Box::new(ty))))
}

fn at_struct(
    emit: &mut FunctionEmitter,
    list: &str,
    index: &str,
    ok: &str,
    name: &str,
    elem: &ValType,
) -> Result<(String, ValType), String> {
    let hit = emit.fresh_label("hit");
    let miss = emit.fresh_label("miss");
    let done = emit.fresh_label("opt");
    let out = emit.fresh_tmp();
    emit.emit_line(format!("  br i1 {ok}, label %{hit}, label %{miss}"));
    emit.start_block(hit.clone());
    let heap = emit.fresh_tmp();
    emit.emit_line(format!(
        "  {heap} = call ptr @naxus_list_ptr_get(ptr {list}, i64 {index})"
    ));
    let copied = copy_struct(emit, name, &heap)?;
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(miss.clone());
    emit.emit_line(format!("  br label %{done}"));
    emit.start_block(done.clone());
    emit.emit_line(format!(
        "  {out} = phi ptr [ {copied}, %{hit} ], [ null, %{miss} ]"
    ));
    Ok((out, ValType::Nullable(Box::new(elem.clone()))))
}

fn drop_fn(emit: &FunctionEmitter, name: &str) -> String {
    if drop_fn_needed(emit, name) {
        format!("@naxus_drop_fields_{name}")
    } else {
        "null".into()
    }
}

fn drop_fn_needed(emit: &FunctionEmitter, name: &str) -> bool {
    emit.di.is_some_and(|di| di.ownership.needs_drop(name))
}
