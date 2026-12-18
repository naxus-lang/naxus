//! LLVM IR をテキストで生成（inkwell / ランタイム LLVM リンクなし）。

use std::collections::HashMap;

mod abi;
mod array;
mod cleanup;
mod collection;
#[cfg(test)]
mod compose_tests;
mod constants;
mod decimal;
mod enums;
#[cfg(test)]
mod generic_factory_tests;
#[cfg(test)]
mod json_list_tests;
mod numeric;
mod object;
mod references;
use naxus_syntax::Numeric;
mod events;
mod output;
mod parallel;
#[cfg(test)]
mod pg_tests;
mod reactive;
mod resume;
mod scopes;
mod string;
mod units;
pub use output::Output;
use scopes::{APP_SCOPE, ScopeFrame, emitted_providers};

use naxus_syntax::ast::{Block, ClassDecl, Expr, FunctionAst, Program, Stmt, StructDecl, TopLevel};
use naxus_syntax::di::{ResolvedDi, provider_order, resolve};
use naxus_syntax::layout::arena_layout;
use naxus_syntax::synthetic_http_handle_method;
use naxus_syntax::{
    ValType, check, extern_param_types, extern_return_type, is_transactional_method,
    method_arg_assignable, method_param_types, method_return_type, monomorph_struct_name,
    plan_const_query, struct_field_decl_type,
};

mod entry;
use naxus_syntax::HTTP_RESPONSE_STRUCT;

#[derive(Debug, Clone, Copy, Default)]
pub enum DiStorage {
    /// 既定: 1 回の `malloc` で DI 閉包を載せ、`run` 後に `free`。
    #[default]
    Arena,
    /// `naxus graph` で候補と判定されたときのみ `--di-stack` で選択可。
    Stack,
}

// LP64 profiles checked against Clang. Keep target selection independent of
// the partition count and reject unverified runtime ABIs.
pub(crate) fn target_header() -> Result<&'static str, String> {
    match (std::env::consts::ARCH, std::env::consts::OS) {
        ("aarch64", "macos") => Ok(
            "target datalayout = \"e-m:o-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-n32:64-S128-Fn32\"\ntarget triple = \"arm64-apple-darwin\"\n",
        ),
        ("x86_64", "macos") => Ok(
            "target datalayout = \"e-m:o-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128\"\ntarget triple = \"x86_64-apple-darwin\"\n",
        ),
        ("aarch64", "linux") => Ok(
            "target datalayout = \"e-m:e-p270:32:32-p271:32:32-p272:64:64-i8:8:32-i16:16:32-i64:64-i128:128-n32:64-S128-Fn32\"\ntarget triple = \"aarch64-unknown-linux-gnu\"\n",
        ),
        ("x86_64", "linux") => Ok(
            "target datalayout = \"e-m:e-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128\"\ntarget triple = \"x86_64-unknown-linux-gnu\"\n",
        ),
        _ => Err("このターゲットのランタイム ABI は未対応です".into()),
    }
}

/// Aligned sizes include tail padding. Object layouts are synthesized after
/// semantic checking and inherit their embedded fields' alignment.
pub(crate) fn allocate_value(di: &ResolvedDi, name: &str, size: &str) -> String {
    let align = di
        .layouts
        .get(name)
        .map(|l| l.align)
        .or_else(|| {
            name.starts_with("obj.").then(|| {
                di.structs[name]
                    .fields
                    .iter()
                    .filter_map(|f| di.layouts.get(&f.type_name).map(|l| l.align))
                    .max()
                    .unwrap_or(1)
            })
        })
        .unwrap_or(1);
    if align >= 16 {
        format!("@aligned_alloc(i64 {align}, i64 {size})")
    } else {
        format!("@malloc(i64 {size})")
    }
}

pub fn emit_module(program: &Program, storage: DiStorage) -> Result<String, String> {
    let mut di = resolve(program)?;
    check(&mut di).map_err(|d| d.to_string())?;
    emit_checked(program, &di, storage)
}

pub fn emit_checked(
    program: &Program,
    di: &ResolvedDi,
    storage: DiStorage,
) -> Result<String, String> {
    Ok(
        emit_units(program, di, storage, 1, "hash", Default::default())?
            .pop()
            .unwrap(),
    )
}

pub fn emit_units(
    program: &Program,
    di: &ResolvedDi,
    storage: DiStorage,
    count: usize,
    partition: &str,
    mode: Output,
) -> Result<Vec<String>, String> {
    let mut di = object::with_object_layouts(di);
    let (mut json_structs, mut list_fills) = crate::json_ir::collect_json_decode_uses(&di);
    // A generic `Json.decode<List<Row>>` is instantiated at the call. The
    // parameter name is not a struct.
    json_structs.retain(|name| di.structs.contains_key(name));
    list_fills.retain(|name| di.structs.contains_key(name));
    list_fills.extend(crate::json_ir::collect_pg_list_fill_specs(&di));
    json_structs.extend(list_fills.iter().cloned());

    let mut out = String::from("; ModuleID = 'naxus'\nsource_filename = \"naxus\"\n\n");
    out.push_str(mode.header()?);
    if mode.host()
        && !matches!(
            method_return_type(&di, &di.entry_class, &di.entry_method).map_err(|e| e.to_string())?,
            ValType::Double
        )
    {
        return Err("host/baremetal の App.run() は double を返してください".into());
    }
    mode.validate(&di)?;
    if !di.parallel.is_empty() {
        parallel::declarations(&mut out);
    }
    if di.decorator_artifacts.regions {
        out.push_str("declare ptr @naxus_frame_new(ptr)\ndeclare ptr @naxus_region_alloc(ptr, i64, i64)\ndeclare ptr @naxus_arena_new(i64)\ndeclare void @naxus_region_close(ptr)\ndeclare ptr @naxus_map_in(ptr, ptr)\n");
        out.push_str("declare ptr @naxus_pool_new(i64, i64, i64)\ndeclare i64 @naxus_pool_insert(ptr, ptr)\ndeclare i32 @naxus_pool_has(ptr, i64)\ndeclare i32 @naxus_pool_remove(ptr, i64)\ndeclare i32 @naxus_pool_get(ptr, i64, ptr)\n");
        for provider in &di.decorator_artifacts.region_factories {
            out.push_str(&format!("declare ptr @naxus_region_open_{provider}(i64)\n"));
        }
        for suffix in ["int", "bool", "f64", "string", "ptr"] {
            out.push_str(&format!(
                "declare ptr @naxus_list_{suffix}_in(ptr, i64, i64, i64)\n"
            ));
        }
    }
    for suffix in ["int", "bool", "f64", "string"] {
        out.push_str(&format!(
            "declare i32 @naxus_list_{suffix}_reserve(ptr, i64)\n"
        ));
    }
    out.push_str("declare i32 @naxus_list_ptr_reserve(ptr, i64, i64, i64)\n");
    out.push_str("declare ptr @malloc(i64)\ndeclare ptr @aligned_alloc(i64, i64)\n");
    out.push_str("declare void @free(ptr)\n");
    if di.decorator_artifacts.provider_subscriptions {
        out.push_str("declare i32 @nx_rx_bind(ptr,ptr,ptr,ptr)\ndeclare i32 @nx_rx_bind_ex(ptr,ptr,ptr,ptr,i32,i64,ptr)\ndeclare i32 @nx_rx_emit(ptr,i64,ptr)\ndeclare void @nx_rx_detach(ptr)\ndeclare void @nx_rx_close(ptr)\n");
    }
    out.push_str("declare i64 @nx_rx_step(ptr,i64,i64,i32,i64,i64,ptr)\ndeclare void @nx_rx_reset(ptr,i64,i64)\n");
    out.push_str("declare i64 @nx_async_cmd(ptr, i32, i64, i64, i64, ptr, ptr)\n");
    out.push_str("declare i64 @nx_async_net(ptr, i32, i64, i64, i64, ptr, ptr)\n");
    out.push_str("declare i64 @nx_async_tls(ptr, i32, i64, i64, i64, ptr, ptr)\n");
    out.push_str("declare void @nx_async_wake(ptr, ptr, ptr, ptr, i64, i32)\n");
    numeric::declarations(&mut out);
    decimal::declarations(&mut out);
    out.push_str("declare void @llvm.trap()\n");
    out.push_str("declare void @naxus_console_log(double)\n");
    out.push_str("declare void @naxus_console_log_int(i64)\n");
    out.push_str("declare void @naxus_console_log_string(ptr)\n");
    out.push_str("declare void @naxus_console_log_many(i32, ptr)\n");
    out.push_str("%Naxus.String = type { ptr, i64 }\n");
    out.push_str("declare void @naxus_print_string(ptr)\n");
    out.push_str("declare ptr @naxus_string_dup(ptr)\n");
    out.push_str("declare void @naxus_string_free(ptr)\n");
    out.push_str("declare void @naxus_map_free(ptr)\n");
    out.push_str("declare void @naxus_list_string_free(ptr)\n");
    out.push_str("declare void @naxus_list_int_free(ptr)\n");
    out.push_str("declare void @naxus_list_ptr_free(ptr, ptr)\n");
    if di.decorator_artifacts.server.is_some() {
        out.push_str("declare double @nx_web_serve(double, ptr, ptr)\n");
    }
    out.push_str("declare double @naxus_http_serve(double, ptr, ptr)\n");
    out.push_str("declare i64 @naxus_http_route_param_int(ptr, ptr)\n");
    out.push_str("declare double @naxus_http_route_param_match(ptr, ptr)\n");
    out.push_str("declare double @naxus_http_route_param_match_int(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_http_route_param_string(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_http_parse_query(ptr)\n");
    out.push_str("declare ptr @naxus_http_get(ptr)\n");
    out.push_str("declare ptr @naxus_map_new()\n");
    out.push_str("declare ptr @naxus_map_new_with_drop(ptr)\n");
    out.push_str("declare i64 @naxus_map_size(ptr)\n");
    out.push_str("declare i32 @naxus_map_has(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_map_take_string(ptr, ptr, ptr)\n");
    out.push_str("declare i32 @naxus_map_try_get_int(ptr, ptr, ptr)\n");
    out.push_str("declare i32 @naxus_map_take_int(ptr, ptr, ptr)\n");
    out.push_str("declare double @naxus_map_set_f64(ptr, ptr, double)\n");
    out.push_str("declare i32 @naxus_map_try_get_f64(ptr, ptr, ptr)\n");
    out.push_str("declare i32 @naxus_map_take_f64(ptr, ptr, ptr)\n");
    out.push_str("declare double @naxus_map_set_bool(ptr, ptr, i8)\n");
    out.push_str("declare i32 @naxus_map_try_get_bool(ptr, ptr, ptr)\n");
    out.push_str("declare i32 @naxus_map_take_bool(ptr, ptr, ptr)\n");
    out.push_str("declare ptr @naxus_map_set_ptr(ptr, ptr, ptr)\n");
    out.push_str("declare ptr @naxus_map_get_ptr(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_map_take_ptr(ptr, ptr)\n");
    out.push_str("declare i32 @naxus_list_string_push(ptr, ptr)\n");
    out.push_str("declare i32 @naxus_list_string_remove(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_list_string_pop(ptr)\n");
    out.push_str("declare i32 @naxus_list_string_set(ptr, i64, ptr)\n");
    out.push_str("declare i32 @naxus_list_int_remove(ptr, i64)\n");
    out.push_str("declare i32 @naxus_list_int_pop(ptr, ptr)\n");
    out.push_str("declare i32 @naxus_list_int_set(ptr, i64, i64)\n");
    out.push_str("declare ptr @naxus_list_f64_new()\n");
    out.push_str("declare void @naxus_list_f64_free(ptr)\n");
    out.push_str("declare i32 @naxus_list_f64_push(ptr, double)\n");
    out.push_str("declare i64 @naxus_list_f64_len(ptr)\n");
    out.push_str("declare i32 @naxus_list_f64_get(ptr, i64, ptr)\n");
    out.push_str("declare i32 @naxus_list_f64_set(ptr, i64, double)\n");
    out.push_str("declare i32 @naxus_list_f64_remove(ptr, double)\n");
    out.push_str("declare i32 @naxus_list_f64_pop(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_list_bool_new()\n");
    out.push_str("declare void @naxus_list_bool_free(ptr)\n");
    out.push_str("declare i32 @naxus_list_bool_push(ptr, i8)\n");
    out.push_str("declare i64 @naxus_list_bool_len(ptr)\n");
    out.push_str("declare i32 @naxus_list_bool_get(ptr, i64, ptr)\n");
    out.push_str("declare i32 @naxus_list_bool_set(ptr, i64, i8)\n");
    out.push_str("declare i32 @naxus_list_bool_remove(ptr, i8)\n");
    out.push_str("declare i32 @naxus_list_bool_pop(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_list_ptr_pop(ptr)\n");
    out.push_str("declare ptr @naxus_list_ptr_replace(ptr, i64, ptr)\n");
    out.push_str("declare ptr @naxus_list_ptr_take_at(ptr, i64)\n");
    out.push_str("declare void @llvm.memset.p0.i64(ptr, i8, i64, i1)\n");
    out.push_str("declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1)\n");
    out.push_str("declare double @naxus_kv_set(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_kv_get(ptr)\n");
    out.push_str("declare double @naxus_kv_del(ptr)\n");
    out.push_str("declare i64 @naxus_json_array_len(ptr)\n");
    out.push_str("declare ptr @naxus_json_array_at(ptr, i64)\n");
    out.push_str("declare ptr @naxus_list_ptr_new()\n");
    out.push_str("declare i32 @naxus_list_value_push(ptr, ptr, i64, i64)\n");
    out.push_str("declare i32 @naxus_list_ptr_push(ptr, ptr)\n");
    out.push_str("declare i64 @naxus_list_ptr_len(ptr)\n");
    out.push_str("declare ptr @naxus_list_ptr_get(ptr, i64)\n");

    out.push_str("declare double @naxus_map_set_string(ptr, ptr, ptr)\n");
    out.push_str("declare ptr @naxus_map_get_string(ptr, ptr)\n");
    out.push_str("declare double @naxus_map_set_point(ptr, ptr, ptr)\n");
    out.push_str("declare double @naxus_map_get_point_into(ptr, ptr, ptr)\n");
    string::declarations(&mut out);
    out.push_str("declare double @naxus_string_eq(ptr, ptr)\n");
    out.push_str("%Naxus.JsonField = type { ptr, i64, i32 }\ndeclare ptr @naxus_json_encode(ptr, i32, ptr, i64)\n");
    out.push_str("declare ptr @naxus_json_parse(ptr)\n");
    out.push_str("declare ptr @naxus_json_parse_value(ptr)\n");
    out.push_str("declare void @naxus_json_free(ptr)\n");
    out.push_str("declare i32 @naxus_json_object_unknown_key(ptr, ptr, i64)\n");
    out.push_str("declare ptr @naxus_json_object_field(ptr, ptr)\n");
    out.push_str("declare i32 @naxus_json_value_kind(ptr)\n");
    out.push_str("declare double @naxus_json_value_as_number(ptr)\n");
    out.push_str("declare i32 @naxus_json_value_as_bool(ptr)\n");
    out.push_str("declare ptr @naxus_json_decimal(ptr)\ndeclare i32 @naxus_json_fill_list_decimal(ptr, ptr)\ndeclare i32 @naxus_json_fill_map_decimal(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_json_value_as_cstr(ptr)\n");
    out.push_str("declare ptr @naxus_json_value_as_object(ptr)\n");
    out.push_str("declare ptr @naxus_json_value_as_array(ptr)\n");
    out.push_str("declare i32 @naxus_json_fill_list_string(ptr, ptr)\n");
    out.push_str("declare i32 @naxus_json_fill_map_string(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_list_string_new()\n");
    out.push_str("declare i64 @naxus_list_string_len(ptr)\n");
    out.push_str("declare ptr @naxus_list_string_get_cstr(ptr, i64)\n");
    out.push_str("declare ptr @naxus_list_int_new()\n");
    out.push_str("declare i64 @naxus_list_int_len(ptr)\n");
    out.push_str("declare i32 @naxus_list_int_push(ptr, i64)\n");
    out.push_str("declare i64 @naxus_list_int_get(ptr, i64)\n");
    out.push_str("declare i32 @naxus_json_fill_list_int(ptr, ptr)\n");
    out.push_str("declare i32 @naxus_json_fill_map_int(ptr, ptr)\n");
    out.push_str("declare double @naxus_map_set_int(ptr, ptr, i64)\n");
    out.push_str("declare i64 @naxus_map_get_int(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_string_from_cstr(ptr)\n");
    out.push_str("declare i64 @strlen(ptr)\n");

    if di.extern_fns.values().any(|f| f.c_abi) {
        out.push_str("declare i32 @naxus_valid_utf8(ptr, i64)\ndeclare ptr @naxus_c_str(ptr)\ndeclare ptr @naxus_c_copy(ptr, i64)\n");
    }
    const LINKED_IN_RT: &[&str] = &["naxus_string_dup"];
    for item in &program.items {
        if let TopLevel::Function(f) = item {
            if f.is_extern && !LINKED_IN_RT.contains(&f.name.as_str()) {
                let declaration = emit_declare_extern_fn(&di, f)?;
                if f.c_abi {
                    let symbol = format!(" @{}(", f.name);
                    if let Some(previous) = out
                        .lines()
                        .find(|line| line.starts_with("declare ") && line.contains(&symbol))
                    {
                        if previous == declaration {
                            continue;
                        }
                        return Err(format!(
                            "{} の C 宣言がランタイムの宣言と一致しません",
                            f.name
                        ));
                    }
                }
                out.push_str(&declaration);
                out.push('\n');
            }
        }
    }

    out.push_str("declare void @naxus_report_error(i32)\n");
    if entry::enabled(&di) {
        out.push_str("%Naxus.State = type { i32, ptr, ptr, double, ptr }\n");
    }
    let mut arena = match storage {
        DiStorage::Arena => Some(arena_layout(&di)?),
        DiStorage::Stack => None,
    };
    if count == 1
        && !mode.host()
        && let Some(layout) = &mut arena
    {
        constants::fold(&mut di, layout);
    }
    emit_class_types(&mut out, &di)?;
    emit_struct_types(&mut out, &di)?;
    cleanup::declare_clones(&mut out);
    let header = std::mem::take(&mut out);
    cleanup::emit_drop_functions(&mut out, &di);
    object::emit_object_drops(&mut out, &di);
    if !json_structs.is_empty() {
        crate::json_ir::emit_json_decode_functions(&mut out, &di, &json_structs)?;
        crate::json_ir::emit_json_decode_object_functions(&mut out, &di, &json_structs)?;
        out.push('\n');
    }
    if !list_fills.is_empty() {
        crate::json_ir::emit_json_list_fill_functions(&mut out, &di, &list_fills)?;
        crate::json_ir::emit_json_decode_list_functions(&mut out, &list_fills)?;
        out.push('\n');
    }
    out.push('\n');
    if entry::enabled(&di) {
        entry::drop_function(&mut out, &di);
    }
    let mut modules: Vec<_> = (0..count).map(|_| units::Unit::default()).collect();
    modules[0].body = out;
    let units::Unit { body, literals } = &mut modules[0];
    object::emit_object_methods(body, &di, literals)?;
    parallel::callbacks(body, &di, literals)?;

    body.push('\n');
    match arena {
        Some(layout) => emit_bootstrap_main_arena(body, &di, mode, layout)?,
        None => emit_bootstrap_main_stack(body, &di, mode)?,
    }
    body.push('\n');
    if !mode.host() {
        body.push_str(emit_lli_exit_wrapper());
    }
    emit_class_methods(&mut modules, &di, partition)?;
    mode.finish(&di, &header, modules)
}

fn optional_payload(ty: &ValType) -> &'static str {
    match ty {
        ValType::Number(n) if n.float() => "double",
        ValType::Number(_) => "i64",
        ValType::Int => "i64",
        ValType::Double => "double",
        _ => "i8",
    }
}

fn type_name(class: &str) -> String {
    format!("%{class}")
}

fn method_symbol(class: &str, method: &str) -> String {
    format!("{class}_{method}")
}

fn init_symbol(class: &str) -> String {
    format!("{class}_init")
}

fn emit_struct_types(out: &mut String, di: &ResolvedDi) -> Result<(), String> {
    let mut names: Vec<_> = di.structs.keys().collect();
    names.sort();
    for name in names {
        let st = di.structs.get(name).expect("validated");
        if !st.type_params.is_empty() {
            continue; // Only monomorphized declarations have a layout.
        }
        out.push_str(&format!("{} = type {{ ", type_name(name)));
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

fn llvm_struct_field_type(type_name: &str) -> &'static str {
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
enum LayoutSlot {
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

fn llvm_slots_for_field(f: &naxus_syntax::ast::StructField, di: &ResolvedDi) -> Vec<LayoutSlot> {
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

fn use_block_copy(name: &str, di: &ResolvedDi) -> bool {
    let st = &di.structs[name];
    !st.tag_only()
        && (st.is_enum()
            || st.fields.iter().any(|f| {
                f.type_name == "Array"
                    || di.structs.get(&f.type_name).is_some_and(|s| !s.tag_only())
            }))
}

fn llvm_slots_for_type_name(name: &str, di: &ResolvedDi) -> Vec<LayoutSlot> {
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

fn struct_field_val_type(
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

fn llvm_field_begin_index(decl: &StructDecl, field: &str, di: &ResolvedDi) -> Result<u32, String> {
    let mut idx = 0u32;
    for f in &decl.fields {
        if f.name == field {
            return Ok(idx);
        }
        idx += llvm_slots_for_field(f, di).len() as u32;
    }
    Err(format!("未知のフィールドです: {field}"))
}

fn struct_field_index(decl: &StructDecl, field: &str, di: &ResolvedDi) -> Result<u32, String> {
    llvm_field_begin_index(decl, field, di)
}

fn emit_class_types(out: &mut String, di: &ResolvedDi) -> Result<(), String> {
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
            out.push_str(&format!("{0} = type {{ }}\n", type_name(name)));
        } else {
            let fields = fields.join(", ");
            out.push_str(&format!("{} = type {{ {fields} }}\n", type_name(name)));
        }
    }
    if program_needs_map_opaque(di) {
        out.push_str("%Map = type { }\n");
    }
    Ok(())
}

fn program_needs_map_opaque(di: &ResolvedDi) -> bool {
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

fn emit_class_methods(
    modules: &mut [units::Unit],
    di: &ResolvedDi,
    partition: &str,
) -> Result<(), String> {
    let owners = units::group(di, modules.len(), partition);
    // Materialize concrete methods on demand. Generated callbacks, object
    // methods and bootstrap code are already present and seed the worklist.
    let mut pending = HashMap::new();
    let mut queue = std::collections::VecDeque::new();
    for name in emitted_providers(di) {
        if name == "Map" {
            continue;
        }
        let owner = if name == &di.entry_class {
            0
        } else {
            owners
                .get(name.as_str())
                .copied()
                .unwrap_or_else(|| units::provider(name, modules.len()))
        };
        let units::Unit {
            body: out,
            literals: string_literals,
        } = &mut modules[owner];
        let class = di.classes.get(name).expect("validated");
        out.push_str(&emit_class_init(class)?);
        out.push('\n');
        for method in &class.methods {
            if !method.type_params.is_empty() {
                continue;
            }
            let symbol = method_symbol(name, &method.name);
            if class
                .decorators
                .iter()
                .chain(&method.decorators)
                .any(|d| di.decorator_artifacts.restrictions.contains_key(&d.name))
            {
                // Contracts also apply to unused decorated methods.
                queue.push_back(symbol.clone());
            }
            if pending
                .insert(symbol.clone(), (owner, class, method, false))
                .is_some()
            {
                return Err(format!("関数定義が衝突しています: {symbol}"));
            }
            if !entry::layers(di, name, &method.name).is_empty()
                && !(name == &di.entry_class && !di.decorator_artifacts.http_handlers.is_empty())
            {
                let wrapper = entry::symbol(di, name, &method.name);
                queue.push_back(wrapper.clone());
                pending.insert(wrapper, (owner, class, method, true));
            }
        }
        if entry::enabled(di) && di.decorator_artifacts.http_handlers.contains(name) {
            out.push_str(&entry::callback(di, name, string_literals)?);
        }
        if let Some(routes) = di.decorator_artifacts.http_routes.get(name) {
            if !routes.is_empty() {
                let handle = synthetic_http_handle_method(routes);
                out.push_str(&emit_class_method(di, class, &handle, string_literals)?);
                out.push('\n');
            }
        }
    }
    let units::Unit {
        body: out,
        literals: string_literals,
    } = &mut modules[0];
    if let Some(map_class) = di.classes.get("Map") {
        if emitted_providers(di).any(|n| n == "Map") {
            out.push_str(&emit_class_init(map_class)?);
            out.push('\n');
        }
        for method in &map_class.methods {
            out.push_str(&emit_class_method(di, map_class, method, string_literals)?);
            out.push('\n');
        }
    }
    for unit in modules.iter() {
        queue.extend(
            units::symbols(&unit.body)
                .filter(|s| pending.contains_key(*s))
                .map(str::to_owned),
        );
    }
    while let Some(symbol) = queue.pop_front() {
        let Some((owner, class, method, dispatch)) = pending.remove(&symbol) else {
            continue;
        };
        let unit = &mut modules[owner];
        let code = emit_method_mode(di, class, method, &mut unit.literals, dispatch)?;
        queue.extend(
            units::symbols(&code)
                .filter(|s| pending.contains_key(*s))
                .map(str::to_owned),
        );
        unit.body.push_str(&code);
        unit.body.push('\n');
    }
    Ok(())
}

fn emit_class_init(class: &ClassDecl) -> Result<String, String> {
    let mut params = vec!["ptr %this".to_string()];
    for p in &class.ctor_params {
        params.push(format!("ptr %{}", p.name));
    }
    let mut s = format!(
        "define void @{}({}) {{\ninit.entry:\n",
        init_symbol(&class.name),
        params.join(", ")
    );
    let base = class.instance_fields.len();
    for (i, f) in class.instance_fields.iter().enumerate() {
        let zero = match f.type_name.as_str() {
            "native" => "ptr null",
            t if naxus_syntax::c_handle_slot(t).is_some() => "ptr null",
            "double" => "double 0.0",
            "int" => "i64 0",
            _ => continue,
        };
        s.push_str(&format!(
            "  %field.{i} = getelementptr {}, ptr %this, i32 0, i32 {i}\n",
            type_name(&class.name)
        ));
        s.push_str(&format!("  store {zero}, ptr %field.{i}, align 8\n"));
    }
    for (i, p) in class.ctor_params.iter().enumerate() {
        let slot = base + i;
        s.push_str(&format!(
            "  %field.{slot} = getelementptr {}, ptr %this, i32 0, i32 {slot}\n",
            type_name(&class.name)
        ));
        s.push_str(&format!(
            "  store ptr %{}, ptr %field.{slot}, align 8\n",
            p.name
        ));
    }
    s.push_str("  ret void\n}\n");
    Ok(s)
}

fn emit_class_method(
    di: &ResolvedDi,
    class: &ClassDecl,
    method: &naxus_syntax::ast::MethodDecl,
    string_literals: &mut Vec<String>,
) -> Result<String, String> {
    emit_method_mode(di, class, method, string_literals, false)
}

fn emit_method_mode(
    di: &ResolvedDi,
    class: &ClassDecl,
    method: &naxus_syntax::ast::MethodDecl,
    string_literals: &mut Vec<String>,
    dispatch: bool,
) -> Result<String, String> {
    if class.name == "Map" {
        return emit_builtin_map_method(di, method);
    }
    if class.name == "List" {
        return Err("内部エラー: 組み込み List は codegen 定義を持ちません".to_string());
    }
    if class.name == "PgConnection" {
        return Err("内部エラー: 組み込み PgConnection は codegen 定義を持ちません".to_string());
    }
    let return_type =
        naxus_syntax::method_decl_return_type(di, class, method).map_err(|d| d.to_string())?;
    let param_types = method_param_types(di, method).map_err(|d| d.to_string())?;
    let mut param_names = vec!["this".to_string()];
    param_names.extend(method.params.iter().map(|p| p.name.clone()));

    let mut field_map: HashMap<String, (u32, String)> = HashMap::new();
    let mut slot: u32 = 0;
    for f in &class.instance_fields {
        field_map.insert(f.name.clone(), (slot, f.type_name.clone()));
        slot += 1;
    }
    for p in &class.ctor_params {
        field_map.insert(p.name.clone(), (slot, p.type_name.clone()));
        slot += 1;
    }

    let transactional =
        !dispatch && is_transactional_method(&di.decorator_artifacts, &class.name, &method.name);
    let mut emit = FnEmit::new_method(
        &param_names,
        param_types,
        MethodContext {
            class_name: class.name.clone(),
            fields: field_map,
        },
        di,
        return_type,
        string_literals,
        transactional,
    );
    emit.routing =
        method.name == "handle" && di.decorator_artifacts.http_routes.contains_key(&class.name);
    if dispatch {
        emit.layers = entry::layers(di, &class.name, &method.name);
        emit.start_layers()?;
        // Only this dispatch wrapper adds entry hooks. Calls within the class
        // use the original symbol, including recursive and delegated calls.
        let call = Expr::MethodCall {
            receiver: Box::new(Expr::This),
            method: method.name.clone(),
            args: method
                .params
                .iter()
                .map(|p| Expr::Variable {
                    name: p.name.clone(),
                    span: None,
                })
                .collect(),
            type_args: vec![],
            span: None,
        };
        emit.emit_stmt(&Stmt::Return(call))?;
    } else {
        if emit.transactional {
            emit.emit_transactional_begin()?;
        }
        if let Some(plan) = di
            .decorator_artifacts
            .compositions
            .get(&(class.name.clone(), method.name.clone()))
        {
            emit.emit_calls(&plan.before)?;
            emit.after_calls = &plan.after;
        }
        let forward = di
            .ownership
            .methods
            .get(&(class.name.clone(), method.name.clone()))
            .and_then(|plan| plan.forward_local.as_ref());
        // Normalize let x = producer(); return x; before allocating owner slots.
        if forward.is_some()
            && matches!(
                emit.return_type,
                ValType::Struct(_)
                    | ValType::Array { .. }
                    | ValType::ListInstance { .. }
                    | ValType::MapInstance { .. }
            )
        {
            let mut body = method.body.clone();
            body.stmts.pop();
            let Some(Stmt::Let {
                init: Some(init), ..
            }) = body.stmts.pop()
            else {
                unreachable!()
            };
            body.stmts.push(Stmt::Return(init));
            emit.emit_block(&body, false)?;
        } else {
            emit.emit_block(&method.body, false)?;
        }
    }
    if !emit.returned {
        if matches!(emit.return_type, ValType::Void) {
            emit.emit_calls(emit.after_calls)?;
            emit.emit_transactional_end()?;
            emit.end_layers()?;
            emit.emit_line("  ret void".to_string());
            emit.returned = true;
        } else {
            return Err("メソッドは return で終わる必要があります".to_string());
        }
    }
    let ret_llvm = llvm_val_type(&emit.return_type);
    let symbol = if dispatch {
        entry::symbol(di, &class.name, &method.name)
    } else {
        method_symbol(&class.name, &method.name)
    };
    // Reuse the exact ABI (including output storage) for a direct body call.
    let mut s = String::from("ptr %this");
    if matches!(emit.return_type, ValType::Struct(_) | ValType::Array { .. }) {
        s.push_str(", ptr %nx.out");
    }
    for p in &method.params {
        let ty = emit
            .param_val_types
            .get(&p.name)
            .ok_or_else(|| format!("内部エラー: 仮引数型がありません: {}", p.name))?;
        match ty {
            ValType::Double => s.push_str(&format!(", double %{}", p.name)),
            ValType::Tag(_) | ValType::Int | ValType::Number(_) => {
                s.push_str(&format!(", {} %{}", llvm_val_type(ty), p.name))
            }
            ValType::Bool => s.push_str(&format!(", i8 %{}", p.name)),
            ValType::Struct(_)
            | ValType::Array { .. }
            | ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => s.push_str(&format!(", {} %{}", llvm_val_type(ty), p.name)),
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
            | ValType::PgConnectionInstance => s.push_str(&format!(", ptr %{}", p.name)),
            ValType::Nullable(inner)
                if matches!(inner.as_ref(), ValType::String | ValType::Decimal) =>
            {
                s.push_str(&format!(", ptr %{}", p.name));
            }
            ValType::Nullable(inner) => match inner.as_ref() {
                ValType::Int | ValType::Number(_) => {
                    s.push_str(&format!(
                        ", i8 %{}_tag, {} %{}",
                        p.name,
                        llvm_val_type(inner),
                        p.name
                    ));
                }
                ValType::Double => {
                    s.push_str(&format!(", i8 %{}_tag, double %{}", p.name, p.name));
                }
                ValType::Bool => {
                    s.push_str(&format!(", i8 %{}_tag, i8 %{}", p.name, p.name));
                }
                ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                    s.push_str(&format!(", i8 %{}_tag, ptr %{}", p.name, p.name));
                }
                _ => {
                    return Err(format!(
                        "メソッド仮引数の nullable 型はプリミティブのみです: {}",
                        p.name
                    ));
                }
            },
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("メソッド仮引数に匿名 struct / void は使えません".to_string());
            }
        }
    }
    s.push_str(entry::extra(di));
    let body = emit.finish_body();
    if !dispatch
        && let Some(layers) = di
            .decorator_artifacts
            .method_hooks
            .get(&(class.name.clone(), method.name.clone()))
    {
        let mut wrapper = FnEmit::new_method(
            &param_names,
            emit.param_val_types,
            emit.method_ctx.unwrap(),
            di,
            emit.return_type,
            string_literals,
            false,
        );
        wrapper.method_boundary = true;
        wrapper.layers = layers;
        wrapper.wrap_method(&symbol, &s)?;
        return Ok(format!(
            "define internal {ret_llvm} @{symbol}.body({s}) {{\n{body}}}\n\
                           define {ret_llvm} @{symbol}({s}) {{\n{}}}\n",
            wrapper.finish_body()
        ));
    }
    Ok(format!("define {ret_llvm} @{symbol}({s}) {{\n{body}}}\n"))
}

fn emit_bootstrap_main_arena(
    out: &mut String,
    di: &ResolvedDi,
    mode: Output,
    layout: naxus_syntax::layout::ArenaLayout,
) -> Result<(), String> {
    let mut s = mode.prologue();
    s.push_str(&format!(
        "  %arena = call ptr @malloc(i64 {})\n",
        layout.total_bytes.max(1)
    ));
    s.push_str("  %arena.failed = icmp eq ptr %arena, null\n  br i1 %arena.failed, label %arena.oom, label %arena.ready\narena.oom:\n");
    if mode.host() {
        s.push_str("  ret i32 5\narena.ready:\n");
    } else {
        if entry::enabled(di) {
            s.push_str("  call void @naxus_report_error(i32 5)\n");
        }
        s.push_str("  ret double 1.0\narena.ready:\n");
    }

    let mut instances: HashMap<String, String> = HashMap::new();
    let mut order = Vec::with_capacity(layout.slots.len());
    for slot in layout.slots {
        let inst = format!("%{}_inst", slot.name);
        s.push_str(&format!(
            "  {inst} = getelementptr i8, ptr %arena, i64 {}\n",
            slot.offset
        ));
        instances.insert(slot.name.clone(), inst);
        order.push(slot.name);
    }
    emit_inits_and_run(&mut s, &order, di, &instances, mode)?;

    s.push_str("  call void @free(ptr %arena)\n");
    s.push_str(mode.epilogue());
    out.push_str(&s);
    Ok(())
}

fn emit_bootstrap_main_stack(
    out: &mut String,
    di: &ResolvedDi,
    mode: Output,
) -> Result<(), String> {
    let order = provider_order(&di.providers, &di.classes)?;
    let mut s = mode.prologue();
    let mut instances: HashMap<String, String> = HashMap::new();

    for class_name in &order {
        let inst = format!("%{class_name}_inst");
        s.push_str(&format!(
            "  {inst} = alloca {}, align 8\n",
            type_name(class_name)
        ));
        instances.insert(class_name.clone(), inst);
    }

    emit_inits_and_run(&mut s, &order, di, &instances, mode)?;
    s.push_str(mode.epilogue());
    out.push_str(&s);
    Ok(())
}

fn emit_inits_and_run(
    s: &mut String,
    order: &[String],
    di: &ResolvedDi,
    instances: &HashMap<String, String>,
    mode: Output,
) -> Result<(), String> {
    for class_name in order {
        let class = di.classes.get(class_name).expect("validated");
        let inst = instances
            .get(class_name)
            .ok_or_else(|| "インスタンスがありません".to_string())?;
        s.push_str(&init_call(class, inst, |dep| {
            instances
                .get(dep)
                .cloned()
                .ok_or_else(|| format!("DI の依存がありません: {dep}"))
        })?);
        s.push('\n');
    }
    if !di.scope_providers.is_empty() {
        scopes::emit_app_scope_table(s, di, instances)?;
    }

    let entry_ptr = &instances[&di.entry_class];
    let checked = entry::enabled(di);
    if checked {
        s.push_str(&entry::init_state(entry_ptr));
    }
    let extra = entry::extra(di);
    let mut started = Vec::new();
    s.push_str("  %app.result = alloca double\n  store double 1.0, ptr %app.result\n");
    for class in order {
        let Some((open, close)) = di.decorator_artifacts.lifecycle.get(class) else {
            continue;
        };
        let i = started.len();
        let status = format!("%open.status.{i}");
        let has_result =
            emit_lifecycle_method_call(s, di, class, open, &instances[class], &status)?;
        if has_result {
            let report = if mode.host() {
                "  store i32 3, ptr %status\n"
            } else {
                "  call void @naxus_report_error(i32 3)\n"
            };
            s.push_str(&format!("  %opened.{i} = fcmp oeq double {status}, 0.0\n  br i1 %opened.{i}, label %started.{i}, label %open.failed.{i}\nopen.failed.{i}:\n{report}  store double {status}, ptr %app.result\n  br label %close.{i}\nstarted.{i}:\n"));
        }
        if checked {
            s.push_str(&format!("  %open.error.{i} = load i32, ptr %nx.state\n  %open.ok.{i} = icmp eq i32 %open.error.{i}, 0\n  br i1 %open.ok.{i}, label %ready.{i}, label %close.{i}\nready.{i}:\n"));
        }
        started.push((class, close));
    }
    let result = "%run.result";
    let run_ret =
        method_return_type(di, &di.entry_class, &di.entry_method).map_err(|d| d.to_string())?;
    let sym = if di.decorator_artifacts.http_handlers.is_empty() {
        entry::symbol(di, &di.entry_class, &di.entry_method)
    } else {
        method_symbol(&di.entry_class, &di.entry_method)
    };
    match run_ret {
        ValType::Double => {
            s.push_str(&format!(
                "  {result} = call double @{sym}(ptr {entry_ptr}{extra})\n"
            ));
        }
        ValType::String => {
            s.push_str(&format!(
                "  %ret_s = call ptr @{sym}(ptr {entry_ptr}{extra})\n"
            ));
            if checked {
                s.push_str("  %string.err = load i32, ptr %nx.state\n  %string.ok = icmp eq i32 %string.err, 0\n  br i1 %string.ok, label %print, label %string.done\nprint:\n");
            }
            s.push_str("  call void @naxus_print_string(ptr %ret_s)\n");
            s.push_str("  call void @naxus_string_free(ptr %ret_s)\n");
            if checked {
                s.push_str("  br label %string.done\nstring.done:\n");
            }
            s.push_str(&format!("  {result} = fadd double 0.0, 0.0\n"));
        }
        ValType::Array { .. }
        | ValType::View(_)
        | ValType::Ref(_)
        | ValType::MutRef(_)
        | ValType::Ptr(_)
        | ValType::Slice(_)
        | ValType::Decimal
        | ValType::Tag(_)
        | ValType::Int
        | ValType::Number(_)
        | ValType::Bool => {
            return Err("App.run() の戻りは double または string である必要があります".to_string());
        }
        ValType::Struct(_) => {
            return Err("App.run() の戻りに struct は使えません（MVP）".to_string());
        }
        ValType::Error
        | ValType::Native
        | ValType::CStr
        | ValType::CBytes
        | ValType::CStrArray
        | ValType::NativeHandle(_)
        | ValType::ClassInstance(_)
        | ValType::Object(_)
        | ValType::MapInstance { .. }
        | ValType::ListInstance { .. }
        | ValType::PgConnectionInstance => {
            return Err(
                "App.run() の戻りに native / Map / List / PgConnection は使えません".to_string(),
            );
        }
        ValType::Nullable(_) => {
            return Err("App.run() の戻りは double または string である必要があります".to_string());
        }
        ValType::AnonStruct(_) | ValType::Void => {
            return Err("App.run() の戻りは double または string である必要があります".to_string());
        }
    }

    s.push_str("  store double %run.result, ptr %app.result\n");
    s.push_str(&format!("  br label %close.{}\n", started.len()));
    for (i, (class, close)) in started.into_iter().enumerate().rev() {
        s.push_str(&format!("close.{}:\n", i + 1));
        reactive::shutdown(s, di, order, instances, i + 1);
        if checked {
            s.push_str(&format!(
                "  %saved.{i} = load %Naxus.State, ptr %nx.state\n  store i32 0, ptr %nx.state\n"
            ));
        }
        let status = format!("%close.status.{i}");
        let close_has_result =
            emit_lifecycle_method_call(s, di, class, close, &instances[class], &status)?;
        if close_has_result {
            s.push_str(&format!("  %closed.{i} = fcmp oeq double {status}, 0.0\n  %prev.{i} = load double, ptr %app.result\n  %next.{i} = select i1 %closed.{i}, double %prev.{i}, double 1.0\n  store double %next.{i}, ptr %app.result\n"));
        }
        if mode.host() && checked {
            s.push_str(&format!("  %close.tag.{i} = load i32, ptr %nx.state\n  %close.clean.{i} = icmp eq i32 %close.tag.{i}, 0\n  %before.close.{i} = load i32, ptr %status\n  %after.close.{i} = select i1 %close.clean.{i}, i32 %before.close.{i}, i32 6\n  store i32 %after.close.{i}, ptr %status\n"));
        }
        if mode.host() && close_has_result {
            s.push_str(&format!("  %prior.{i} = load i32, ptr %status\n  %post.{i} = select i1 %closed.{i}, i32 %prior.{i}, i32 6\n  store i32 %post.{i}, ptr %status\n"));
        }
        if checked {
            s.push_str(&format!("  call void @nx.drop.error(ptr %nx.state)\n  store %Naxus.State %saved.{i}, ptr %nx.state\n"));
        }
        s.push_str(&format!("  br label %close.{i}\n"));
    }
    s.push_str("close.0:\n");
    reactive::shutdown(s, di, order, instances, 0);
    // Also reached if open failed after acquiring a handle.
    for class in order.iter().rev() {
        for (i, field) in di.classes[class].instance_fields.iter().enumerate().rev() {
            if let Some(tag) = naxus_syntax::c_handle_slot(&field.type_name) {
                let inst = &instances[class];
                let release = &di.native_releases[tag];
                let id = format!("c.{class}.{i}");
                s.push_str(&format!(
                    "  %{id}.slot = getelementptr %{class}, ptr {inst}, i32 0, i32 {i}
  %{id}.value = load ptr, ptr %{id}.slot
  %{id}.has = icmp ne ptr %{id}.value, null
  br i1 %{id}.has, label %{id}.release, label %{id}.done
{id}.release:
  call void @{release}(ptr %{id}.value)
  br label %{id}.done
{id}.done:
"
                ));
            }
        }
    }
    if checked {
        s.push_str("  %error = load i32, ptr %nx.state\n  %success = icmp eq i32 %error, 0\n  br i1 %success, label %app.done, label %app.error\napp.error:\n  %mapped = icmp eq i32 %error, 4\n  br i1 %mapped, label %handled, label %unhandled\nhandled:\n  %exit.slot = getelementptr %Naxus.State, ptr %nx.state, i32 0, i32 3\n  %mapped.exit = load double, ptr %exit.slot\n  store double %mapped.exit, ptr %app.result\n  br label %app.done\nunhandled:\n  call void @nx.drop.error(ptr %nx.state)\n");
        s.push_str(if mode.host() {
            "  store i32 %error, ptr %status\n"
        } else {
            "  call void @naxus_report_error(i32 %error)\n"
        });
        s.push_str("  store double 1.0, ptr %app.result\n  br label %app.done\napp.done:\n");
    }
    s.push_str("  %ret = load double, ptr %app.result\n");
    Ok(())
}

fn emit_lifecycle_method_call(
    s: &mut String,
    di: &ResolvedDi,
    class_name: &str,
    method: &str,
    inst: &str,
    status: &str,
) -> Result<bool, String> {
    let ret = method_return_type(di, class_name, method).map_err(|d| d.to_string())?;
    let sym = method_symbol(class_name, method);
    let extra = entry::extra(di);
    let lhs = if ret == ValType::Double {
        format!("{status} = ")
    } else {
        String::new()
    };
    s.push_str(&format!(
        "  {lhs}call {} @{sym}(ptr {inst}{extra})\n",
        llvm_val_type(&ret)
    ));
    Ok(ret == ValType::Double)
}

fn init_call(
    class: &ClassDecl,
    inst_ptr: &str,
    mut dependency: impl FnMut(&str) -> Result<String, String>,
) -> Result<String, String> {
    let mut args = vec![format!("ptr {inst_ptr}")];
    for dep in &class.ctor_params {
        if dep.type_name == "native" {
            args.push("ptr null".to_string());
            continue;
        }
        let dep_ptr = dependency(&dep.type_name)?;
        args.push(format!("ptr {dep_ptr}"));
    }
    Ok(format!(
        "  call void @{}({})",
        init_symbol(&class.name),
        args.join(", ")
    ))
}

fn emit_lli_exit_wrapper() -> &'static str {
    "\n; lli 実行用\n\
define i32 @main() {\n\
entry:\n\
  %naxus_ret = call double @__naxus_user_main()\n\
  %exit = fptosi double %naxus_ret to i32\n\
  ret i32 %exit\n\
}\n"
}

fn emit_declare_extern_fn(di: &ResolvedDi, func: &FunctionAst) -> Result<String, String> {
    if func.c_abi {
        return abi::signature(di, func).map(|s| s.declare(func));
    }
    let ret_ty = extern_return_type(di, func).map_err(|d| d.to_string())?;
    let param_tys = extern_param_types(di, func).map_err(|d| d.to_string())?;
    let mut params = Vec::new();
    let result = if matches!(ret_ty, ValType::Array { .. }) {
        params.push("ptr, i64".to_owned());
        "void"
    } else {
        llvm_val_type(&ret_ty)
    };
    for p in &func.params {
        let ty = param_tys
            .get(&p.name)
            .ok_or_else(|| format!("内部エラー: 仮引数型がありません: {}", p.name))?;
        params.push(
            if matches!(ty, ValType::Slice(_)) {
                "ptr, i64"
            } else {
                llvm_val_type(ty)
            }
            .to_owned(),
        );
    }
    Ok(format!(
        "declare {} @{}({})",
        result,
        &func.name,
        params.join(", ")
    ))
}

fn llvm_fn_name(name: &str) -> String {
    if name == "main" {
        "__naxus_user_main".to_string()
    } else {
        name.to_string()
    }
}

fn param_types_llvm(argc: usize) -> String {
    std::iter::repeat_n("double", argc)
        .collect::<Vec<_>>()
        .join(", ")
}

fn param_names_llvm(args: &[String]) -> String {
    args.iter()
        .map(|name| format!("double %{name}"))
        .collect::<Vec<_>>()
        .join(", ")
}

struct MethodContext {
    class_name: String,
    fields: HashMap<String, (u32, String)>,
}

struct EmittedBlock {
    label: String,
    insts: Vec<String>,
}

struct FnEmit<'a> {
    param_names: HashMap<String, ()>,
    param_val_types: HashMap<String, ValType>,
    local_allocas: HashMap<String, (String, ValType)>,
    cleanup: cleanup::Cleanup,
    guard: Option<(bool, String, String)>,
    park_next: bool,
    events: bool,
    group: Option<Box<resume::Group>>,
    scopes: Vec<ScopeFrame>,
    entry_allocas: Vec<String>,
    blocks: Vec<EmittedBlock>,
    cur_block: usize,
    tmp: usize,
    label_id: usize,
    returned: bool,
    method_ctx: Option<MethodContext>,
    di: Option<&'a ResolvedDi>,
    return_type: ValType,
    string_literals: &'a mut Vec<String>,
    last_json_decode_ok: Option<String>,
    transactional: bool,
    txn_pg_owner: Option<String>,
    layers: &'a [naxus_syntax::CallComposition],
    active: usize,
    http_callback: bool,
    method_boundary: bool,
    use_out: bool,
    string_cursors: HashMap<(String, bool), String>,
    in_hook: bool,
    routing: bool,
    txn_active: bool,
    after_calls: &'a [Expr],
}

impl<'a> FnEmit<'a> {
    fn new_fn(args: &[String], string_literals: &'a mut Vec<String>) -> Self {
        let param_val_types = args.iter().map(|a| (a.clone(), ValType::Double)).collect();
        Self::new_inner(
            args,
            param_val_types,
            None,
            None,
            ValType::Double,
            string_literals,
            false,
        )
    }

    fn new_method(
        args: &[String],
        param_val_types: HashMap<String, ValType>,
        ctx: MethodContext,
        di: &'a ResolvedDi,
        return_type: ValType,
        string_literals: &'a mut Vec<String>,
        transactional: bool,
    ) -> Self {
        Self::new_inner(
            args,
            param_val_types,
            Some(ctx),
            Some(di),
            return_type,
            string_literals,
            transactional,
        )
    }

    fn emit_calls(&mut self, calls: &[Expr]) -> Result<(), String> {
        for call in calls {
            let mark = self.temp_mark();
            self.emit_expr(call)?;
            self.finish_temps(mark);
        }
        Ok(())
    }

    fn emit_transactional_begin(&mut self) -> Result<(), String> {
        if !self.transactional {
            return Ok(());
        }
        if self.txn_pg_owner.is_some() {
            return Ok(());
        }
        let spec = self.transaction_spec()?.clone();
        let (class_name, pg_idx) = {
            let ctx = self
                .method_ctx
                .as_ref()
                .ok_or_else(|| "内部エラー: transactional メソッド ctx がありません".to_string())?;
            let idx = ctx
                .fields
                .values()
                .filter(|(_, ty)| ty.as_str() == spec.owner)
                .map(|(index, _)| *index)
                .min()
                .ok_or_else(|| {
                    format!(
                        "class {}: トランザクションには ctor 注入の {} が必要です",
                        ctx.class_name, spec.owner
                    )
                })?;
            (ctx.class_name.clone(), idx)
        };
        let tmp_gep = self.fresh_tmp();
        let pg_inst = self.fresh_tmp();
        self.emit_line(format!(
            "  {tmp_gep} = getelementptr {}, ptr %this, i32 0, i32 {pg_idx}",
            type_name_mangled(&class_name)
        ));
        self.emit_line(format!("  {pg_inst} = load ptr, ptr {tmp_gep}, align 8"));
        self.txn_pg_owner = Some(pg_inst.clone());
        let begin = method_symbol(&spec.owner, &spec.begin);
        self.emit_line(format!(
            "  %txn.status = call double @{begin}(ptr {pg_inst}, ptr %nx.state)"
        ));
        self.guard()?;
        self.require_status("%txn.status", 1)?;
        self.txn_active = true;
        Ok(())
    }

    fn transaction_spec(&self) -> Result<naxus_syntax::TransactionSpec, String> {
        self.di
            .and_then(|di| di.decorator_artifacts.transaction.clone())
            .ok_or_else(|| "トランザクションの開始と終了が宣言されていません".to_string())
    }

    fn transaction_handle(&mut self, owner: &str) -> Result<String, String> {
        let spec = self.transaction_spec()?;
        self.emit_pg_handle(&spec.owner, owner, &spec.handle)
    }

    fn emit_transactional_end(&mut self) -> Result<(), String> {
        if !self.transactional {
            return Ok(());
        }
        self.txn_active = false;
        self.end_transaction(true)?;
        self.txn_active = true;
        Ok(())
    }

    fn end_transaction(&mut self, commit: bool) -> Result<(), String> {
        let owner = self
            .txn_pg_owner
            .clone()
            .ok_or("トランザクションの接続がありません")?;
        let spec = self.transaction_spec()?;
        let handle = self.transaction_handle(&owner)?;
        let end = method_symbol(&spec.owner, &spec.end);
        let status = self.fresh_tmp();
        let flag = if commit { "1.0" } else { "0.0" };
        let saved = self.fresh_tmp();
        if !commit {
            self.emit_line(format!("  {saved} = load %Naxus.State, ptr %nx.state"));
            self.emit_line("  store i32 0, ptr %nx.state".into());
        }
        self.emit_line(format!("  {status} = call double @{end}(ptr {owner}, ptr {handle}, double {flag}, ptr %nx.state)"));
        if commit {
            self.guard()?;
            self.require_status(&status, 2)?;
        } else {
            self.emit_line(format!("  store %Naxus.State {saved}, ptr %nx.state"));
        }
        Ok(())
    }

    fn new_inner(
        args: &[String],
        param_val_types: HashMap<String, ValType>,
        method_ctx: Option<MethodContext>,
        di: Option<&'a ResolvedDi>,
        return_type: ValType,
        string_literals: &'a mut Vec<String>,
        transactional: bool,
    ) -> Self {
        let param_names = args.iter().map(|a| (a.clone(), ())).collect();
        Self {
            param_names,
            param_val_types,
            local_allocas: HashMap::new(),
            cleanup: cleanup::Cleanup::default(),
            guard: None,
            park_next: false,
            events: false,
            group: None,
            scopes: Vec::new(),
            entry_allocas: Vec::new(),
            blocks: vec![EmittedBlock {
                label: "method.entry".to_string(),
                insts: Vec::new(),
            }],
            cur_block: 0,
            tmp: 0,
            label_id: 0,
            returned: false,
            method_ctx,
            di,
            return_type,
            string_literals,
            last_json_decode_ok: None,
            transactional,
            txn_pg_owner: None,
            layers: &[],
            active: 0,
            http_callback: false,
            method_boundary: false,
            use_out: false,
            string_cursors: Default::default(),
            in_hook: false,
            routing: false,
            txn_active: false,
            after_calls: &[],
        }
    }

    fn fresh_tmp(&mut self) -> String {
        let n = self.tmp;
        self.tmp += 1;
        format!("%tmp.{n}")
    }

    fn fresh_label(&mut self, prefix: &str) -> String {
        let n = self.label_id;
        self.label_id += 1;
        format!("{prefix}.{n}")
    }

    fn emit_line(&mut self, line: String) {
        self.blocks[self.cur_block].insts.push(line);
    }

    fn start_block(&mut self, label: String) {
        self.blocks.push(EmittedBlock {
            label,
            insts: Vec::new(),
        });
        self.cur_block = self.blocks.len() - 1;
    }

    fn finish_body(&self) -> String {
        let mut out = String::new();
        for (i, block) in self.blocks.iter().enumerate() {
            if i > 0 {
                out.push('\n');
            }
            out.push_str(&format!("{}:\n", block.label));
            if i == 0 {
                for a in &self.entry_allocas {
                    out.push_str(a);
                    out.push('\n');
                }
            }
            for inst in &block.insts {
                if self.events && inst.trim_start().starts_with("ret ") {
                    out.push_str("  call i64 @nx_async_cmd(ptr %nx.events, i32 99, i64 0, i64 0, i64 0, ptr null, ptr null)\n");
                }
                out.push_str(inst);
                out.push('\n');
            }
        }
        out
    }

    fn declare_local(&mut self, name: &str, init: Option<&Expr>) -> Result<(), String> {
        let (init_val, ty) = if let Some(init_expr) = init {
            self.emit_expr(init_expr)?
        } else {
            (String::new(), ValType::Double)
        };
        if name.starts_with("flow.")
            && ty == ValType::String
            && matches!(init, Some(Expr::Index { .. }))
        {
            self.require_allocation(&init_val)?;
        }
        if let Some(frame) = self.group.as_ref().and_then(|g| g.dynamic.as_ref()) {
            if !matches!(ty, ValType::Int | ValType::Bool | ValType::Double) {
                return Err("可変長 Task のローカルはスカラーにしてください".into());
            }
            if let Some(slot) = frame.slots.get(name).cloned() {
                self.local_allocas
                    .insert(name.into(), (slot.clone(), ty.clone()));
                if init.is_some() {
                    self.store_val(&slot, ty, &init_val)?;
                }
                return Ok(());
            }
        }
        if matches!(ty, ValType::NativeHandle(_)) {
            self.take_temp(&init_val);
            self.track_owner(name, &init_val, ty.clone());
        }
        let ptr = self.fresh_tmp();
        if let Some((id, count, dispatch)) = self.group.as_ref().and_then(|g| g.batch) {
            let scalar = match ty {
                ValType::Int => "i64",
                ValType::Bool => "i8",
                _ => return Err("共有する Task のローカルには int / boolean が必要です".into()),
            };
            // The input slot belongs to this lane until completion.
            // Its parameter can use the same storage, even across yields.
            let input = match init {
                Some(Expr::Call { callee, args }) if callee == "#resume:load" => {
                    let Some(Expr::Variable { name, .. }) = args.first() else {
                        return Err("invalid lane input".into());
                    };
                    Some(
                        self.local_allocas
                            .get(name)
                            .ok_or("missing lane input")?
                            .0
                            .clone(),
                    )
                }
                _ => None,
            };
            let storage = input.clone().unwrap_or_else(|| {
                self.entry_allocas.push(format!(
                    "  {ptr}.lanes = alloca [{count} x {scalar}], align 8"
                ));
                format!("{ptr}.lanes")
            });
            // Reload the lane address on every dispatch, including resumes.
            let insts = &mut self.blocks[dispatch].insts;
            insts.insert(
                insts.len() - 1,
                format!("  {ptr} = getelementptr {scalar}, ptr {storage}, i64 %async.{id}.index"),
            );
            self.local_allocas
                .insert(name.into(), (ptr.clone(), ty.clone()));
            if init.is_some() && input.is_none() {
                self.store_val(&ptr, ty, &init_val)?;
            }
            return Ok(());
        }
        match ty {
            ValType::Array { element, len } => {
                let local = if init.is_some_and(|expr| {
                    naxus_syntax::ownership::binding(expr, &ty)
                        == naxus_syntax::ownership::Action::Move
                }) {
                    init_val
                } else {
                    let dst = self.array_destination(element, len);
                    self.copy_array(&dst, &init_val, element, len);
                    dst
                };
                self.local_allocas.insert(name.into(), (local, ty));
                return Ok(());
            }
            ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => {
                self.local_allocas.insert(name.into(), (init_val, ty));
                return Ok(());
            }
            ValType::Double => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca double, align 8"));
            }
            ValType::Tag(_) | ValType::Int | ValType::Number(_) => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca {}, align 8", llvm_val_type(&ty)));
            }
            ValType::Bool => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca i8, align 1"));
            }
            ValType::String | ValType::Decimal => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca ptr, align 8"));
                let owned = self.owned_string(&init_val);
                if (self.events || name.starts_with("flow.")) && owned != init_val {
                    self.require_allocation(&owned)?;
                }
                self.emit_line(format!("  store ptr {owned}, ptr {ptr}, align 8"));
                self.own_string_slot(name, &ptr);
                self.local_allocas.insert(name.into(), (ptr, ty));
                return Ok(());
            }
            ValType::Struct(_)
            | ValType::Object(_)
            | ValType::MapInstance { .. }
            | ValType::ListInstance { .. } => {
                let expr = init.ok_or("所有値には初期化式が必要です")?;
                self.bind_aggregate(name, expr, &init_val, &ty);
                let saved = if self.group.is_some() && !matches!(ty, ValType::Struct(_)) {
                    // A suspended task can be reached directly from the dispatch block.
                    // Keep the pointer in the parent frame instead of an SSA register.
                    let slot = format!("%async.saved.{}", self.tmp);
                    self.entry_allocas
                        .push(format!("  {slot} = alloca ptr, align 8"));
                    self.emit_line(format!("  store ptr {init_val}, ptr {slot}, align 8"));
                    slot
                } else {
                    init_val
                };
                self.local_allocas.insert(name.into(), (saved, ty));
                return Ok(());
            }
            ValType::Error
            | ValType::Native
            | ValType::CStr
            | ValType::CBytes
            | ValType::CStrArray
            | ValType::NativeHandle(_)
            | ValType::ClassInstance(_) => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca ptr, align 8"));
            }
            ValType::PgConnectionInstance => {
                if self.take_temp(&init_val) {
                    self.track_owner(name, &init_val, ty.clone());
                }
                self.local_allocas.insert(name.into(), (init_val, ty));
                return Ok(());
            }
            ValType::Nullable(inner) => {
                return self.declare_nullable_local(name, inner.as_ref(), &init_val);
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("匿名 struct / void は let に使えません".to_string());
            }
        }
        self.local_allocas
            .insert(name.to_string(), (ptr.clone(), ty.clone()));
        if init.is_some() {
            self.store_val(&ptr, ty, &init_val)?;
        }
        Ok(())
    }

    fn store_val(&mut self, ptr: &str, ty: ValType, val: &str) -> Result<(), String> {
        match ty {
            ValType::Double => {
                self.emit_line(format!("  store double {val}, ptr {ptr}, align 8"));
            }
            ValType::Number(n) => {
                self.emit_line(format!("  store {} {val}, ptr {ptr}", numeric::llvm(n)))
            }
            ValType::Tag(_) | ValType::Int => {
                self.emit_line(format!("  store i64 {val}, ptr {ptr}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  store i8 {val}, ptr {ptr}, align 1"));
            }
            ValType::String | ValType::Decimal => {
                let dup = self.fresh_tmp();
                self.emit_line(format!("  {dup} = call ptr @naxus_string_dup(ptr {val})"));
                self.emit_line(format!("  store ptr {dup}, ptr {ptr}, align 8"));
            }
            ValType::Array { element, len } => self.copy_array(ptr, val, element, len),
            ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => {
                return Err("Slice は再代入できません".into());
            }
            ValType::Struct(struct_name) => {
                self.emit_copy_struct_all_fields(ptr, val, &struct_name)?;
            }
            ValType::Error
            | ValType::Native
            | ValType::CStr
            | ValType::CBytes
            | ValType::CStrArray
            | ValType::NativeHandle(_)
            | ValType::ClassInstance(_)
            | ValType::Object(_)
            | ValType::MapInstance { .. }
            | ValType::ListInstance { .. }
            | ValType::PgConnectionInstance => {
                self.emit_line(format!("  store ptr {val}, ptr {ptr}, align 8"));
            }
            ValType::Nullable(_) => {
                return Err("nullable への代入は MVP 未対応です".to_string());
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("匿名 struct / void は store できません".to_string());
            }
        }
        Ok(())
    }

    fn emit_copy_struct_all_fields(
        &mut self,
        dest: &str,
        src: &str,
        struct_name: &str,
    ) -> Result<(), String> {
        self.emit_line(format!(
            "  call void @nx.copy.{struct_name}(ptr {dest}, ptr {src})"
        ));
        Ok(())
    }

    fn load_local(&mut self, ptr: &str, ty: &ValType) -> String {
        let tmp = self.fresh_tmp();
        match ty {
            ValType::Double => {
                self.emit_line(format!("  {tmp} = load double, ptr {ptr}, align 8"));
            }
            ValType::Number(n) => {
                self.emit_line(format!("  {tmp} = load {}, ptr {ptr}", numeric::llvm(*n)))
            }
            ValType::Tag(_) | ValType::Int => {
                self.emit_line(format!("  {tmp} = load i64, ptr {ptr}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  {tmp} = load i8, ptr {ptr}, align 1"));
            }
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
            | ValType::PgConnectionInstance => {
                self.emit_line(format!("  {tmp} = load ptr, ptr {ptr}, align 8"));
            }
            ValType::Struct(_)
            | ValType::Array { .. }
            | ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => {
                return ptr.to_string();
            }
            ValType::Nullable(inner)
                if matches!(
                    inner.as_ref(),
                    ValType::String | ValType::Decimal | ValType::NativeHandle(_)
                ) =>
            {
                self.emit_line(format!("  {tmp} = load ptr, ptr {ptr}, align 8"));
            }
            ValType::Nullable(_) => {
                return ptr.to_string();
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return ptr.to_string();
            }
        }
        tmp
    }

    fn emit_block(&mut self, block: &Block, tail_expr_ok: bool) -> Result<Option<String>, String> {
        let mark = self.local_mark();
        let outer = self.local_allocas.clone();
        let outer_json = self.last_json_decode_ok.clone();
        let mut last_val = None;
        for stmt in &block.stmts {
            if self.returned {
                break;
            }
            last_val = self.emit_stmt(stmt)?;
        }
        self.leave_block(mark);
        self.local_allocas = outer;
        self.last_json_decode_ok = outer_json;
        Ok(if tail_expr_ok { last_val } else { None })
    }

    fn emit_stmt(&mut self, stmt: &Stmt) -> Result<Option<String>, String> {
        let mark = self.temp_mark();
        let result = self.emit_stmt_inner(stmt)?;
        if !self.returned {
            self.finish_temps(mark);
        }
        Ok(result)
    }

    fn emit_stmt_inner(&mut self, stmt: &Stmt) -> Result<Option<String>, String> {
        match stmt {
            Stmt::Let {
                name,
                type_ann,
                init,
            } => {
                if let (Some(tr), Some(Expr::Null)) = (type_ann, init)
                    && tr.name == "Ptr"
                {
                    let t =
                        naxus_syntax::resolve_type_ref(self.di.ok_or("型情報がありません")?, tr)
                            .map_err(|e| e.to_string())?;
                    self.local_allocas.insert(name.clone(), ("null".into(), t));
                    return Ok(None);
                }
                self.declare_local(name, init.as_ref())?;
                Ok(None)
            }
            Stmt::SetField { field, value } if self.current_object().is_some() => {
                self.emit_object_set_field(field, value)?;
                Ok(None)
            }
            Stmt::SetField { field, value } => {
                let (addr, ty) = self.this_field_address(field)?;
                if let ValType::Nullable(inner) = &ty
                    && matches!(**inner, ValType::NativeHandle(_))
                {
                    let new = if matches!(value, Expr::Null) {
                        "null".to_owned()
                    } else {
                        self.emit_expr(value)?.0
                    };
                    let old = self.load_local(&addr, &ty);
                    self.emit_line(format!("  store ptr {new}, ptr {addr}, align 8"));
                    self.take_temp(&new);
                    self.emit_drop(&old, inner);
                    return Ok(None);
                }
                if ty == ValType::Native && matches!(value, Expr::Null) {
                    self.store_val(&addr, ty, "null")?;
                    return Ok(None);
                }
                let (v, value_ty) = self.emit_expr(value)?;
                if !matches!(ty, ValType::Int | ValType::Double | ValType::Native) || value_ty != ty
                {
                    return Err(format!("this.{field} への代入の型が一致しません"));
                }
                self.store_val(&addr, ty, &v)?;
                Ok(None)
            }
            Stmt::WithScope {
                field,
                scope,
                binding,
                body,
            } => {
                self.emit_with_scope(field, scope, binding, body)?;
                Ok(None)
            }
            Stmt::Throw(expr) => {
                self.emit_throw(expr)?;
                self.returned = true;
                Ok(None)
            }
            Stmt::Return(expr) => {
                if !self.scopes.is_empty() {
                    return Err("withScope の本体では return を使えません".to_string());
                }
                let (value, _) = self.emit_expr_target(
                    expr,
                    matches!(self.return_type, ValType::Struct(_) | ValType::Array { .. }),
                )?;
                // Snapshot borrowed strings before hooks can mutate their owner.
                let string_result = matches!(self.return_type, ValType::String | ValType::Decimal)
                    || matches!(&self.return_type,ValType::Nullable(inner) if **inner==ValType::String);
                let value = if string_result {
                    self.owned_string(&value)
                } else {
                    value
                };
                if string_result {
                    self.own_temp(&value, &ValType::String);
                }
                self.emit_calls(self.after_calls)?;
                self.emit_transactional_end()?;
                self.end_layers()?;
                if string_result {
                    self.take_temp(&value);
                }
                let result = match self.return_type.clone() {
                    ValType::Array { element, len } => {
                        self.copy_array("%nx.out", &value, element, len);
                        "%nx.out".into()
                    }
                    ValType::Struct(name) => {
                        self.give_away(expr, &value);
                        if value != "%nx.out" {
                            let fields = self.fresh_tmp();
                            self.emit_line(format!("  {fields} = load %{name}, ptr {value}"));
                            self.emit_line(format!("  store %{name} {fields}, ptr %nx.out"));
                        }
                        "%nx.out".to_string()
                    }
                    ValType::Object(_)
                    | ValType::ListInstance { .. }
                    | ValType::MapInstance { .. } => {
                        self.give_away(expr, &value);
                        value
                    }
                    _ => value,
                };
                self.finish_temps(0);
                self.emit_drops(0);
                let ret_llvm = llvm_val_type(&self.return_type);
                self.emit_line(format!("  ret {ret_llvm} {result}"));
                self.returned = true;
                Ok(None)
            }
            Stmt::Expr(expr) => Ok(Some(self.emit_expr(expr)?.0)),
            Stmt::Match { subject, arms } => {
                self.emit_match(subject, arms)?;
                Ok(None)
            }
            Stmt::If { cond, .. } if matches!(cond,Expr::Call{callee,..} if callee=="#rx:check") => {
                Ok(None)
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => self.emit_if_stmt(cond, then_branch, else_branch.as_ref()),
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => self.emit_for_stmt(init.as_deref(), cond.as_ref(), step.as_ref(), body),
            Stmt::Block(b) => self.emit_block(b, false),
        }
    }

    fn emit_if_stmt(
        &mut self,
        cond: &Expr,
        then_branch: &Block,
        else_branch: Option<&Block>,
    ) -> Result<Option<String>, String> {
        let cmp = self.emit_condition_i1(cond)?;
        let then_label = self.fresh_label("then");
        let else_label = self.fresh_label("else");
        let merge_label = self.fresh_label("ifcont");
        self.emit_line(format!(
            "  br i1 {cmp}, label %{then_label}, label %{else_label}"
        ));

        self.start_block(then_label.clone());
        self.emit_block(then_branch, false)?;
        if !self.returned {
            self.emit_line(format!("  br label %{merge_label}"));
        }
        let then_ret = self.returned;
        self.returned = false;

        self.start_block(else_label.clone());
        if let Some(eb) = else_branch {
            self.emit_block(eb, false)?;
        }
        if !self.returned {
            self.emit_line(format!("  br label %{merge_label}"));
        }
        let else_ret = self.returned;
        self.returned = then_ret && else_ret;

        if !(then_ret && else_ret) {
            self.start_block(merge_label);
        }
        Ok(None)
    }

    fn emit_for_stmt(
        &mut self,
        init: Option<&Stmt>,
        cond: Option<&Expr>,
        step: Option<&Expr>,
        body: &Block,
    ) -> Result<Option<String>, String> {
        let mark = self.local_mark();
        let outer = self.local_allocas.clone();
        let outer_json = self.last_json_decode_ok.clone();
        if let Some(init_stmt) = init {
            self.emit_stmt(init_stmt)?;
        }
        let header = self.fresh_label("forcond");
        let body_label = self.fresh_label("forbody");
        let step_label = self.fresh_label("forstep");
        let exit_label = self.fresh_label("forexit");

        self.emit_line(format!("  br label %{header}"));
        self.start_block(header.clone());
        if let Some(c) = cond {
            let cmp = self.emit_condition_i1(c)?;
            self.emit_line(format!(
                "  br i1 {cmp}, label %{body_label}, label %{exit_label}"
            ));
        } else {
            self.emit_line(format!("  br label %{body_label}"));
        }
        self.start_block(body_label.clone());
        self.emit_block(body, false)?;
        if !self.returned {
            self.emit_line(format!("  br label %{step_label}"));
            self.start_block(step_label);
            if let Some(s) = step {
                let temps = self.temp_mark();
                let _ = self.emit_expr(s)?;
                self.finish_temps(temps);
            }
            self.emit_line(format!("  br label %{header}"));
        } else if cond.is_none() {
            self.leave_block(mark);
            return Ok(None); // 無条件ループの本体は必ず return する。
        }
        self.returned = false; // 条件が最初から偽なら本体は実行されない。
        self.start_block(exit_label);
        self.leave_block(mark);
        self.local_allocas = outer;
        self.last_json_decode_ok = outer_json;
        Ok(None)
    }

    fn emit_console_log(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        debug_assert!(!args.is_empty(), "check should reject empty console.log");
        for arg in args {
            let (val, ty) = self.emit_expr(arg)?;
            match ty {
                ValType::Double => {
                    self.emit_line(format!("  call void @naxus_console_log(double {val})"));
                }
                ValType::Number(n) => self.log_numeric(n, &val),
                ValType::Int => {
                    self.emit_line(format!("  call void @naxus_console_log_int(i64 {val})"));
                }
                ValType::String | ValType::Decimal => {
                    self.emit_line(format!("  call void @naxus_console_log_string(ptr {val})"));
                }
                _ => {
                    return Err(
                        "console.log の引数は double / int / string のみです（codegen）"
                            .to_string(),
                    );
                }
            }
        }
        let zero = self.fresh_tmp();
        self.emit_line(format!("  {zero} = fadd double 0.0, 0.0"));
        Ok((zero, ValType::Double))
    }

    fn emit_http_parse_query(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        if args.len() != 1 {
            return Err("Http.parseQuery は 1 引数です".to_string());
        }
        let (query, _) = self.emit_expr(&args[0])?;
        let tmp = self.fresh_tmp();
        self.emit_line(format!(
            "  {tmp} = call ptr @naxus_http_parse_query(ptr {query})"
        ));
        Ok((
            tmp,
            ValType::MapInstance {
                key_type: "string".to_string(),
                value_type: "string".to_string(),
            },
        ))
    }

    fn emit_http_get(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        if args.len() != 1 {
            return Err("Http.get は 1 引数です".to_string());
        }
        let (url, _) = self.emit_expr(&args[0])?;
        let tmp = self.fresh_tmp();
        self.emit_line(format!("  {tmp} = call ptr @naxus_http_get(ptr {url})"));
        Ok((tmp, ValType::String))
    }

    fn emit_http_serve(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        if args.len() != 2 {
            return Err("Http.serve は 2 引数です".to_string());
        }
        let (port, _) = self.emit_expr(&args[0])?;
        let Expr::Field { object, field } = &args[1] else {
            return Err("Http.serve の第2引数は this.フィールドです".to_string());
        };
        if !matches!(object.as_ref(), Expr::This) {
            return Err("Http.serve の第2引数は this.フィールドです".to_string());
        }
        let (inst_ptr, handler_ty) = self.emit_field_ptr(object.as_ref(), field)?;
        let ValType::ClassInstance(handler_class) = handler_ty else {
            return Err("Http.serve の第2引数はクラス型フィールドです".to_string());
        };
        let (inst_ptr, handle_sym) = if self.di.is_some_and(entry::enabled) {
            let ctx = self.fresh_tmp();
            let app_slot = self.fresh_tmp();
            let app = self.fresh_tmp();
            let handler_slot = self.fresh_tmp();
            self.entry_allocas
                .push(format!("  {ctx} = alloca ptr, i32 2, align 8"));
            self.emit_line(format!(
                "  {app_slot} = getelementptr %Naxus.State, ptr %nx.state, i32 0, i32 1"
            ));
            self.emit_line(format!("  {app} = load ptr, ptr {app_slot}"));
            self.emit_line(format!("  store ptr {app}, ptr {ctx}"));
            self.emit_line(format!(
                "  {handler_slot} = getelementptr ptr, ptr {ctx}, i32 1"
            ));
            self.emit_line(format!("  store ptr {inst_ptr}, ptr {handler_slot}"));
            (ctx, format!("nx.http.{handler_class}"))
        } else {
            (inst_ptr, method_symbol(&handler_class, "handle"))
        };
        let tmp = self.fresh_tmp();
        let serve = if self
            .di
            .is_some_and(|di| di.decorator_artifacts.server.as_ref() == Some(&handler_class))
        {
            "nx_web_serve"
        } else {
            "naxus_http_serve"
        };
        self.emit_line(format!(
            "  {tmp} = call double @{serve}(double {port}, ptr {inst_ptr}, ptr @{handle_sym})"
        ));
        Ok((tmp, ValType::Double))
    }

    fn emit_struct_field_load(
        &mut self,
        struct_name: &str,
        struct_ptr: &str,
        field: &str,
    ) -> Result<(String, ValType), String> {
        let (idx, fty) = {
            let di = self
                .di
                .as_ref()
                .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
            let decl = di
                .structs
                .get(struct_name)
                .ok_or_else(|| format!("struct が見つかりません: {struct_name}"))?;
            let idx = struct_field_index(decl, field, di)?;
            let fty = struct_field_val_type(di, struct_name, field)?;
            (idx, fty)
        };
        let ret_ty = fty.clone();
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr {struct_ptr}, i32 0, i32 {idx}",
            type_name(struct_name)
        ));
        let loaded = self.fresh_tmp();
        match fty {
            ValType::Array { .. } => return Ok((gep, ret_ty)),
            ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => {
                return Err("Slice はフィールドに保持できません".into());
            }
            ValType::Double => {
                self.emit_line(format!("  {loaded} = load double, ptr {gep}, align 8"));
            }
            ValType::Number(n) => {
                self.emit_line(format!("  {loaded} = load {}, ptr {gep}", numeric::llvm(n)))
            }
            ValType::Tag(_) | ValType::Int => {
                self.emit_line(format!("  {loaded} = load i64, ptr {gep}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  {loaded} = load i8, ptr {gep}, align 1"));
            }
            ValType::String | ValType::Decimal => {
                self.emit_line(format!("  {loaded} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Struct(_) => return Ok((gep, ret_ty)),
            ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                self.emit_line(format!("  {loaded} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Error
            | ValType::Native
            | ValType::CStr
            | ValType::CBytes
            | ValType::CStrArray
            | ValType::NativeHandle(_)
            | ValType::ClassInstance(_)
            | ValType::Object(_)
            | ValType::PgConnectionInstance => {
                return Err("struct フィールドに native / PgConnection は使えません".to_string());
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("struct フィールドに匿名 struct / void は使えません".to_string());
            }
            ValType::Nullable(inner)
                if matches!(inner.as_ref(), ValType::String | ValType::Decimal) =>
            {
                self.emit_line(format!("  {loaded} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Nullable(inner) => match inner.as_ref() {
                ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                    let val_gep = self.struct_field_gep(struct_name, struct_ptr, idx as u32 + 1);
                    self.emit_line(format!(
                        "  {loaded} = load {}, ptr {val_gep}",
                        llvm_val_type(&inner)
                    ));
                }
                ValType::Struct(_) => {
                    return Err("nullable struct フィールドの読み取りは未対応です".to_string());
                }
                ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                    let val_gep = self.fresh_tmp();
                    self.emit_line(format!(
                        "  {val_gep} = getelementptr {}, ptr {struct_ptr}, i32 0, i32 {}",
                        type_name(struct_name),
                        idx + 1
                    ));
                    self.emit_line(format!("  {loaded} = load ptr, ptr {val_gep}, align 8"));
                }
                _ => {
                    return Err("nullable フィールドの読み取りは未対応です".to_string());
                }
            },
        }
        Ok((loaded, ret_ty))
    }

    fn resolve_struct_inst_name(
        &self,
        type_name: &str,
        type_args: &[String],
    ) -> Result<String, String> {
        let di = self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let decl = di
            .structs
            .get(type_name)
            .ok_or_else(|| format!("struct が見つかりません: {type_name}"))?;
        if decl.type_params.is_empty() {
            if !type_args.is_empty() {
                return Err(format!("struct `{type_name}` に型引数は付けられません"));
            }
            Ok(type_name.to_string())
        } else {
            if type_args.len() != decl.type_params.len() {
                return Err(format!(
                    "struct `{type_name}` の型引数の数が合いません（期待 {}, 得た {}）",
                    decl.type_params.len(),
                    type_args.len()
                ));
            }
            let inst = monomorph_struct_name(type_name, type_args);
            if !di.structs.contains_key(&inst) {
                return Err(format!(
                    "単態化 struct `{inst}` が DI にありません（check を通してください）"
                ));
            }
            Ok(inst)
        }
    }

    fn zero_struct(&mut self, name: &str, dst: &str) {
        if use_block_copy(name, self.di.expect("checked layout")) {
            self.emit_line(format!("  call void @llvm.memset.p0.i64(ptr {dst}, i8 0, i64 ptrtoint (ptr getelementptr (%{name}, ptr null, i32 1) to i64), i1 false)"));
        } else {
            self.emit_line(format!("  store %{name} zeroinitializer, ptr {dst}"));
        }
    }

    fn struct_destination(&mut self, name: &str) -> String {
        if self.use_out && self.return_type == ValType::Struct(name.into()) {
            return "%nx.out".into();
        }
        let tmp = self.fresh_tmp();
        self.entry_allocas.push(format!("  {tmp} = alloca %{name}"));
        tmp
    }

    fn emit_struct_lit(
        &mut self,
        st_name: &str,
        fields: &[(String, Expr)],
    ) -> Result<(String, ValType), String> {
        let di = self
            .di
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let field_decls = &di
            .structs
            .get(st_name)
            .ok_or_else(|| format!("struct が見つかりません: {st_name}"))?
            .fields;
        let tmp = self.struct_destination(st_name);
        self.zero_struct(st_name, &tmp);
        let ty = ValType::Struct(st_name.to_string());
        self.own_temp(&tmp, &ty);
        let mut slot: u32 = 0;
        for field_decl in field_decls {
            let slot_start = slot;
            let slot_count = llvm_slots_for_field(field_decl, di).len() as u32;
            slot += slot_count;

            let entry = fields.iter().find(|(n, _)| n == &field_decl.name);
            let write_null = match entry {
                None => {
                    if !field_decl.nullable {
                        return Err(format!(
                            "struct リテラルにフィールド {} がありません",
                            field_decl.name
                        ));
                    }
                    true
                }
                Some((_, Expr::Null)) => {
                    if !field_decl.nullable {
                        return Err(format!(
                            "struct リテラル: {} に null は使えません",
                            field_decl.name
                        ));
                    }
                    true
                }
                Some((
                    _,
                    Expr::Ternary {
                        cond,
                        then_expr,
                        else_expr,
                    },
                )) if field_decl.nullable && matches!(**then_expr, Expr::Null) => {
                    // The zeroed destination already represents the absent field.
                    let skip = self.emit_condition_i1(cond)?;
                    let present = self.fresh_label("field.present");
                    let done = self.fresh_label("field.done");
                    self.emit_line(format!("  br i1 {skip}, label %{done}, label %{present}"));
                    self.start_block(present);
                    let mark = self.temp_mark();
                    let (v, t) = self.emit_expr(else_expr)?;
                    self.store_struct_field_value(st_name, &tmp, slot_start, field_decl, &v, &t)?;
                    self.finish_temps(mark);
                    self.emit_line(format!("  br label %{done}"));
                    self.start_block(done);
                    false
                }
                Some((_, expr)) => {
                    let (v, val_ty) = self.emit_expr(expr)?;
                    self.store_struct_field_value(
                        st_name, &tmp, slot_start, field_decl, &v, &val_ty,
                    )?;
                    false
                }
            };
            if write_null {
                self.store_struct_field_null(st_name, &tmp, slot_start, field_decl)?;
            }
        }
        Ok((tmp, ty))
    }

    fn struct_field_gep(&mut self, st_name: &str, base: &str, slot: u32) -> String {
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr {base}, i32 0, i32 {slot}",
            type_name(st_name)
        ));
        gep
    }

    fn store_struct_field_null(
        &mut self,
        st_name: &str,
        base: &str,
        slot_start: u32,
        field: &naxus_syntax::ast::StructField,
    ) -> Result<(), String> {
        if field.nullable && matches!(field.type_name.as_str(), "string" | "decimal") {
            let gep = self.struct_field_gep(st_name, base, slot_start);
            self.emit_line(format!("  store ptr null, ptr {gep}, align 8"));
            return Ok(());
        }
        if field.nullable {
            let gep_tag = self.struct_field_gep(st_name, base, slot_start);
            self.emit_line(format!("  store i8 0, ptr {gep_tag}, align 1"));
            let gep_val = self.struct_field_gep(st_name, base, slot_start + 1);
            match field.type_name.as_str() {
                "int" => self.emit_line(format!("  store i64 0, ptr {gep_val}, align 8")),
                "double" => self.emit_line(format!("  store double 0.0, ptr {gep_val}, align 8")),
                "boolean" => self.emit_line(format!("  store i8 0, ptr {gep_val}, align 1")),
                "List" | "Map" => {
                    self.emit_line(format!("  store ptr null, ptr {gep_val}, align 8"));
                }
                name if Numeric::named(name).is_some() => {
                    let ty = llvm_struct_field_type(name);
                    self.emit_line(format!("  store {ty} zeroinitializer, ptr {gep_val}"));
                }
                other => return Err(format!("未対応の nullable 型です: {other}")),
            }
            return Ok(());
        }
        Err("内部エラー: 非 nullable フィールドに null を書こうとしました".to_string())
    }

    fn store_struct_field_value(
        &mut self,
        st_name: &str,
        base: &str,
        slot_start: u32,
        field: &naxus_syntax::ast::StructField,
        v: &str,
        val_ty: &ValType,
    ) -> Result<(), String> {
        if matches!(
            val_ty,
            ValType::ListInstance { .. } | ValType::MapInstance { .. }
        ) && !self.take_temp(v)
        {
            return Err(format!(
                "{}.{} に借用中のコレクションを格納できません",
                st_name, field.name
            ));
        }
        if field.nullable && matches!(field.type_name.as_str(), "string" | "decimal") {
            if !matches!(val_ty, ValType::String | ValType::Decimal) {
                return Err("nullable string フィールドの型が一致しません".to_string());
            }
            let gep = self.struct_field_gep(st_name, base, slot_start);
            let dup = self.owned_string(v);
            self.emit_line(format!("  store ptr {dup}, ptr {gep}, align 8"));
            return Ok(());
        }
        if field.nullable {
            let gep_tag = self.struct_field_gep(st_name, base, slot_start);
            self.emit_line(format!("  store i8 1, ptr {gep_tag}, align 1"));
            let gep_val = self.struct_field_gep(st_name, base, slot_start + 1);
            match val_ty {
                ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                    self.emit_line(format!(
                        "  store {} {v}, ptr {gep_val}",
                        llvm_val_type(val_ty)
                    ));
                }
                ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                    self.emit_line(format!("  store ptr {v}, ptr {gep_val}, align 8"));
                }
                _ => return Err("nullable フィールドの型が一致しません".to_string()),
            }
            return Ok(());
        }
        let gep = self.struct_field_gep(st_name, base, slot_start);
        match val_ty {
            ValType::Array { element, len } => self.copy_array(&gep, v, *element, *len),
            ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => {
                return Err("Slice はフィールドに保持できません".into());
            }
            ValType::Double => {
                self.emit_line(format!("  store double {v}, ptr {gep}, align 8"));
            }
            ValType::Number(n) => {
                self.emit_line(format!("  store {} {v}, ptr {gep}", numeric::llvm(*n)))
            }
            ValType::Tag(_) | ValType::Int => {
                self.emit_line(format!("  store i64 {v}, ptr {gep}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  store i8 {v}, ptr {gep}, align 1"));
            }
            ValType::String | ValType::Decimal => {
                let dup = self.owned_string(v);
                self.emit_line(format!("  store ptr {dup}, ptr {gep}, align 8"));
            }
            ValType::Struct(nested_name) => {
                if field.type_name != *nested_name {
                    return Err(format!(
                        "フィールド {} の型が一致しません（期待 {}, 得た {nested_name}）",
                        field.name, field.type_name
                    ));
                }
                if self.take_temp(v) {
                    self.move_into_field(st_name, base, slot_start, v, nested_name);
                } else {
                    let copy = self.fresh_tmp();
                    self.entry_allocas
                        .push(format!("  {copy} = alloca %{nested_name}"));
                    self.emit_copy_struct_all_fields(&copy, v, nested_name)?;
                    self.move_into_field(st_name, base, slot_start, &copy, nested_name);
                }
            }
            ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                self.emit_line(format!("  store ptr {v}, ptr {gep}, align 8"));
            }
            ValType::Error
            | ValType::Native
            | ValType::CStr
            | ValType::CBytes
            | ValType::CStrArray
            | ValType::NativeHandle(_)
            | ValType::ClassInstance(_)
            | ValType::Object(_)
            | ValType::PgConnectionInstance
            | ValType::Nullable(_) => {
                return Err("struct リテラルに未対応のフィールド型です".to_string());
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("struct リテラルに匿名 struct / void は使えません".to_string());
            }
        }
        Ok(())
    }

    fn try_emit_generic_factory(
        &mut self,
        call: &Expr,
    ) -> Option<Result<(String, ValType), String>> {
        let di = self.di?;
        let caller = di.classes.get(&self.method_ctx.as_ref()?.class_name)?;
        match naxus_syntax::generic_factory_value(di, caller, call) {
            Ok(Some(value)) => Some(self.emit_expr(value)),
            Ok(None) => None,
            Err(e) => Some(Err(e)),
        }
    }

    fn try_emit_const_query(&mut self, call: &Expr) -> Option<Result<(String, ValType), String>> {
        let di = self.di?;
        let caller = di.classes.get(&self.method_ctx.as_ref()?.class_name)?;
        let plan = match plan_const_query(di, Some(caller), call) {
            Ok(Some(p)) => p,
            Ok(None) => return None,
            Err(e) => return Some(Err(e)),
        };
        if plan.returns_text {
            let sql_id = intern_string_literal(self.string_literals, &plan.sql);
            // The literal is not owned. Callers free a method result, so hand back a copy.
            let global = format!("@naxus.str.{sql_id}");
            let owned = self.fresh_tmp();
            self.emit_line(format!(
                "  {owned} = call ptr @naxus_string_dup(ptr {global})"
            ));
            return Some(Ok((owned, ValType::String)));
        }
        if !di.structs.contains_key(&plan.row_struct) {
            return Some(Err(format!(
                "行 struct `{}` が DI にありません（check を通してください）",
                plan.row_struct
            )));
        }
        let Some(receiver) = plan.call_receiver else {
            return Some(Err("クエリの実行メソッドがありません".to_string()));
        };
        let (owner, owner_ty) = match self.emit_expr(receiver) {
            Ok(v) => v,
            Err(e) => return Some(Err(e)),
        };
        let ValType::ClassInstance(owner_class) = owner_ty else {
            return Some(Err("クエリの実行先はクラスである必要があります".to_string()));
        };
        let sql = Expr::String(plan.sql.clone());
        let (body, body_ty) =
            match self.emit_instance_call(owner, owner_class, &plan.executor(), &[sql]) {
                Ok(v) => v,
                Err(e) => return Some(Err(e)),
            };
        if plan.direct {
            return Some(Ok((body, body_ty)));
        }
        if body_ty != ValType::String {
            return Some(Err("クエリの結果は string である必要があります".to_string()));
        }
        let sym = crate::json_ir::json_list_decode_symbol_name(&plan.row_struct);
        let list = self.fresh_tmp();
        self.emit_line(format!("  {list} = call ptr @{sym}(ptr {body})"));
        self.emit_line(format!("  call void @naxus_string_free(ptr {body})"));
        let bad = self.fresh_tmp();
        let flag = self.fresh_tmp();
        self.emit_line(format!("  {bad} = icmp eq ptr {list}, null"));
        self.emit_line(format!("  {flag} = zext i1 {bad} to i8"));
        self.last_json_decode_ok = Some(flag);
        Some(Ok((
            list,
            ValType::ListInstance {
                element_type: plan.row_struct,
                anon_element: None,
            },
        )))
    }

    fn emit_pg_connection_open(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        let slot = self.fresh_tmp();
        self.entry_allocas
            .push(format!("  {slot} = alloca %LegacyPg, align 8"));
        self.emit_line(format!("  call void @LegacyPg_init(ptr {slot})"));
        self.own_temp(&slot, &ValType::PgConnectionInstance);
        self.emit_instance_call(slot.clone(), "LegacyPg".into(), "connect", args)?;
        Ok((slot, ValType::PgConnectionInstance))
    }

    fn emit_user_pg_connection_method(
        &mut self,
        recv_ptr: String,
        method: &str,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        self.emit_instance_call(
            recv_ptr,
            "LegacyPg".into(),
            if method == "close" {
                "disconnect"
            } else {
                method
            },
            args,
        )
    }

    fn emit_kv_set(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        if args.len() != 2 {
            return Err("Kv.set は 2 引数です".to_string());
        }
        let (k, _) = self.emit_expr(&args[0])?;
        let (v, _) = self.emit_expr(&args[1])?;
        let tmp = self.fresh_tmp();
        self.emit_line(format!(
            "  {tmp} = call double @naxus_kv_set(ptr {k}, ptr {v})"
        ));
        Ok((tmp, ValType::Double))
    }

    fn emit_kv_get(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        if args.len() != 1 {
            return Err("Kv.get は 1 引数です".to_string());
        }
        let (k, _) = self.emit_expr(&args[0])?;
        let tmp = self.fresh_tmp();
        self.emit_line(format!("  {tmp} = call ptr @naxus_kv_get(ptr {k})"));
        Ok((self.owned_string(&tmp), ValType::String))
    }

    fn emit_kv_del(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        if args.len() != 1 {
            return Err("Kv.del は 1 引数です".to_string());
        }
        let (k, _) = self.emit_expr(&args[0])?;
        let tmp = self.fresh_tmp();
        self.emit_line(format!("  {tmp} = call double @naxus_kv_del(ptr {k})"));
        Ok((tmp, ValType::Double))
    }

    fn this_field_address(&mut self, field: &str) -> Result<(String, ValType), String> {
        let Some(ctx) = self.method_ctx.as_ref() else {
            return Err("フィールド参照はクラスメソッド内のみです".to_string());
        };
        let (index, type_name) = ctx
            .fields
            .get(field)
            .ok_or_else(|| format!("未知のフィールドです: {field}"))?
            .clone();
        let owner = ctx.class_name.clone();
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr %this, i32 0, i32 {index}",
            type_name_mangled(&owner)
        ));
        Ok((gep, class_field_val_type(&type_name)))
    }

    fn emit_field_ptr(&mut self, object: &Expr, field: &str) -> Result<(String, ValType), String> {
        if !matches!(object, Expr::This) {
            return Err("this.x のみ対応しています".to_string());
        }
        let (addr, ty) = self.this_field_address(field)?;
        Ok((self.load_local(&addr, &ty), ty))
    }

    fn emit_pg_handle(
        &mut self,
        owner: &str,
        pg_inst: &str,
        field: &str,
    ) -> Result<String, String> {
        let (handle, ty) = self.emit_class_field_load(owner, pg_inst, field)?;
        if ty != ValType::Native {
            return Err(format!("{owner}.{field} は native である必要があります"));
        }
        Ok(handle)
    }

    fn emit_class_field_load(
        &mut self,
        class_name: &str,
        inst_ptr: &str,
        field: &str,
    ) -> Result<(String, ValType), String> {
        let di = self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let class = di
            .classes
            .get(class_name)
            .ok_or_else(|| format!("クラスが見つかりません: {class_name}"))?;
        let (index, field_ty) = class
            .instance_fields
            .iter()
            .enumerate()
            .find(|(_, f)| f.name == field)
            .map(|(i, f)| (i as u32, f.type_name.as_str()))
            .or_else(|| {
                let base = class.instance_fields.len() as u32;
                class
                    .ctor_params
                    .iter()
                    .enumerate()
                    .find(|(_, p)| p.name == field)
                    .map(|(i, p)| (base + i as u32, p.type_name.as_str()))
            })
            .ok_or_else(|| format!("未知のフィールドです: {field}"))?;
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr {inst_ptr}, i32 0, i32 {index}",
            type_name(class_name)
        ));
        let ty = class_field_val_type(field_ty);
        Ok((self.load_local(&gep, &ty), ty))
    }

    fn emit_expr(&mut self, expr: &Expr) -> Result<(String, ValType), String> {
        self.emit_expr_target(expr, false)
    }

    // A nested argument must never claim the destination of the outer call.
    fn emit_expr_target(
        &mut self,
        expr: &Expr,
        use_out: bool,
    ) -> Result<(String, ValType), String> {
        let previous = std::mem::replace(&mut self.use_out, use_out);
        let result = self.emit_expr_inner(expr);
        self.use_out = previous;
        let (value, ty) = result?;
        if naxus_syntax::ownership::temporary(expr, &ty).is_some() {
            self.own_temp(&value, &ty);
        }
        Ok((value, ty))
    }

    fn emit_expr_inner(&mut self, expr: &Expr) -> Result<(String, ValType), String> {
        match expr {
            Expr::Call { callee, args } if callee.starts_with("#guard:") => {
                self.guard_op(callee, args)
            }
            Expr::Call { callee, .. } if callee.starts_with("#rx:borrow:") => {
                Ok((String::new(), ValType::Void))
            }
            Expr::Call { callee, args } if callee.starts_with("#rx:") => self.rx_op(callee, args),
            Expr::Call { callee, args } if callee.starts_with("#event:") => {
                self.event_op(callee, args)
            }
            Expr::Call { callee, args } if callee.starts_with("#resume:") => {
                self.resume_op(callee, args)
            }
            Expr::Call { callee, args } if callee.starts_with("#parallel:") => {
                self.parallel_op(callee, args)
            }
            Expr::Arrow { .. } => Err("未解決のアロー関数".into()),
            Expr::Number(n) => Ok((format_float(*n), ValType::Double)),
            Expr::Variant {
                name,
                variant,
                args,
                ..
            } => self.emit_variant(name, variant, args.as_deref()),
            Expr::Int(n) => Ok((n.to_string(), ValType::Int)),
            Expr::Bool(b) => Ok((if *b { "1" } else { "0" }.to_string(), ValType::Bool)),
            Expr::Null => Err(
                "null リテラルは codegen 文脈がありません（check で struct 初期化に限定）"
                    .to_string(),
            ),
            Expr::String(s) => {
                let id = intern_string_literal(self.string_literals, s);
                Ok((format!("@naxus.str.{id}"), ValType::String))
            }
            Expr::This => Ok((
                "%this".to_string(),
                self.current_object()
                    .map_or(ValType::Native, ValType::Object),
            )),
            Expr::ArrayLit { elements } => self.array_literal(elements),
            Expr::Variable { name, span: _ } => {
                if self.param_names.contains_key(name) {
                    if name == "this" {
                        return Ok(("%this".to_string(), ValType::Native));
                    }
                    if let Some(ty) = self.param_val_types.get(name) {
                        return match ty {
                            ValType::Array { .. }
                            | ValType::View(_)
                            | ValType::Ref(_)
                            | ValType::MutRef(_)
                            | ValType::Ptr(_)
                            | ValType::Slice(_)
                            | ValType::Struct(_)
                            | ValType::Error
                            | ValType::Native
                            | ValType::CStr
                            | ValType::CBytes
                            | ValType::CStrArray
                            | ValType::NativeHandle(_)
                            | ValType::ClassInstance(_)
                            | ValType::Object(_) => Ok((format!("%{name}"), ty.clone())),
                            ValType::Double => Ok((format!("%{name}"), ValType::Double)),
                            ValType::Tag(_) | ValType::Int | ValType::Number(_) => {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::Bool => Ok((format!("%{name}"), ValType::Bool)),
                            ValType::String | ValType::Decimal => {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::MapInstance { .. } | ValType::ListInstance { .. } => {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::PgConnectionInstance => Ok((format!("%{name}"), ty.clone())),
                            ValType::Nullable(inner)
                                if matches!(inner.as_ref(), ValType::String | ValType::Decimal) =>
                            {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::Nullable(inner) => match inner.as_ref() {
                                ValType::Int
                                | ValType::Double
                                | ValType::Number(_)
                                | ValType::Bool => Ok((format!("%{name}"), ty.clone())),
                                _ => {
                                    Err("メソッド仮引数の nullable struct は未対応です".to_string())
                                }
                            },
                            ValType::AnonStruct(_) | ValType::Void => {
                                Err("メソッド仮引数に匿名 struct / void は使えません".to_string())
                            }
                        };
                    }
                    return Ok((format!("%{name}"), ValType::Double));
                }
                if let Some((ptr, ty)) = self.local_allocas.get(name).cloned() {
                    let ptr = self.resume_pointer(ptr);
                    match ty {
                        ValType::Array { .. }
                        | ValType::View(_)
                        | ValType::Ref(_)
                        | ValType::MutRef(_)
                        | ValType::Ptr(_)
                        | ValType::Slice(_)
                        | ValType::Struct(_)
                        | ValType::Object(_)
                        | ValType::MapInstance { .. }
                        | ValType::ListInstance { .. }
                        | ValType::PgConnectionInstance => Ok((ptr, ty)),
                        ValType::Nullable(inner) => Ok((
                            self.load_nullable_local(&ptr, &inner),
                            inner.as_ref().clone(),
                        )),
                        _ => Ok((self.load_local(&ptr, &ty), ty)),
                    }
                } else {
                    Err(format!("未定義の変数です: {name}"))
                }
            }
            Expr::Index { object, index } => collection::emit_list_index(self, object, index),
            Expr::IndexAssign {
                object,
                index,
                value,
            } => {
                collection::emit_index_assign(self, object, index, value)?;
                Ok(("0".into(), ValType::Void))
            }
            Expr::Field { object, field } => {
                if let Expr::Index { object, index } = object.as_ref() {
                    return collection::try_indexed_field(self, object, index, field);
                }
                if matches!(object.as_ref(), Expr::This) && self.current_object().is_some() {
                    return self.emit_object_field(field);
                }
                let (obj, obj_ty) = self.emit_expr(object)?;
                if let ValType::View(n) = &obj_ty {
                    return self.view_field(&obj, n, field);
                }
                let obj_ty = match obj_ty {
                    ValType::Ref(t) | ValType::MutRef(t) => *t,
                    t => t,
                };
                if let ValType::Struct(struct_name) = obj_ty {
                    return self.emit_struct_field_load(&struct_name, &obj, field);
                }
                if let ValType::ClassInstance(class_name) = obj_ty {
                    return self.emit_class_field_load(&class_name, &obj, field);
                }
                if !matches!(object.as_ref(), Expr::This) {
                    return Err(
                        "フィールドアクセスは struct / class 変数または this を想定しています"
                            .to_string(),
                    );
                }
                let (ptr, val_ty) = self.emit_field_ptr(object, field)?;
                Ok((ptr, val_ty))
            }
            Expr::StructLit { type_name, fields } => self.emit_struct_lit(type_name, fields),
            Expr::AnonStructLit { .. } => {
                Err("匿名 struct は単独ではコード生成できません".to_string())
            }
            Expr::New {
                region,
                type_name,
                type_args,
                entries,
                struct_fields,
                ..
            } => {
                if self.di.is_some_and(|d| d.views.contains_key(type_name)) {
                    return self.emit_view(type_name, struct_fields);
                }
                if type_name == "Array" {
                    self.zero_array(type_args)
                } else if type_name == "List" {
                    let element_type = type_args[0].clone();
                    let suffix = cleanup::list_suffix(&element_type);
                    let ptr = self.fresh_tmp();
                    if let Some((owner, cap)) = region {
                        let arena = self.region(owner)?;
                        let di = self.di.unwrap();
                        let layout = di.layouts.get(&element_type);
                        let (stride, align) =
                            if suffix == "ptr" && !di.ownership.needs_drop(&element_type) {
                                let l = layout.ok_or("List の要素配置がありません")?;
                                (l.size, l.align)
                            } else {
                                (0, 8)
                            };
                        self.emit_line(format!("  {ptr} = call ptr @naxus_list_{suffix}_in(ptr {arena}, i64 {cap}, i64 {stride}, i64 {align})"));
                    } else {
                        self.emit_line(format!("  {ptr} = call ptr @naxus_list_{suffix}_new()"));
                    }
                    self.require_allocation(&ptr)?;
                    let ty = ValType::ListInstance {
                        element_type,
                        anon_element: None,
                    };
                    self.own_temp(&ptr, &ty);
                    Ok((ptr, ty))
                } else if type_name == "Map" {
                    self.emit_new_map(
                        type_args,
                        entries,
                        region.as_ref().map(|(n, _)| self.region(n)).transpose()?,
                    )
                } else if self
                    .di
                    .is_some_and(|di| naxus_syntax::runtime_object(di, type_name).is_some())
                {
                    self.emit_new_object(
                        type_name,
                        struct_fields,
                        region.as_ref().map(|(n, _)| self.region(n)).transpose()?,
                    )
                } else {
                    let inst = self.resolve_struct_inst_name(type_name, type_args)?;
                    self.emit_struct_lit(&inst, struct_fields)
                }
            }
            Expr::MethodCall {
                receiver,
                method,
                type_args,
                args,
                span: _,
            } => {
                if let Some(v) = self.pool_operation(receiver, method, args)? {
                    return Ok(v);
                }
                if matches!(receiver.as_ref(),Expr::Variable{name,..} if name=="#layout") {
                    let n = naxus_syntax::layout::query(
                        self.di.ok_or("型情報がありません")?,
                        &mut HashMap::new(),
                        method,
                        type_args,
                        args,
                    )?;
                    return Ok((n.to_string(), ValType::Int));
                }
                if matches!(
                    receiver.as_ref(),
                    Expr::ArrayLit { .. }
                        | Expr::New { .. }
                        | Expr::String(_)
                        | Expr::Binary { .. }
                        | Expr::Index { .. }
                        | Expr::Ternary { .. }
                ) && (method == "slice" || naxus_syntax::StringMethod::named(method).is_some())
                {
                    let (p, ty) = self.emit_expr(receiver)?;
                    if matches!(ty, ValType::Array { .. } | ValType::Slice(_)) {
                        return self.sequence_method(&p, &ty, method, args);
                    }
                    if let ValType::Object(owner) = ty {
                        return self.emit_instance_call(p, owner, method, args);
                    }
                    return self.string_method(&p, method, args);
                }
                if matches!(method.as_str(), "divide" | "round")
                    && let Some(mode) = args.last().and_then(naxus_syntax::rounding_mode)
                {
                    let (lhs, ty) = self.emit_expr(receiver)?;
                    if ty != ValType::Decimal {
                        return Err("decimal の丸めには decimal 型が必要です".into());
                    }
                    let (rhs, scale) = if method == "divide" {
                        (self.emit_expr(&args[0])?.0, &args[1])
                    } else {
                        (self.decimal_const("1"), &args[0])
                    };
                    let places = self.emit_expr(scale)?.0;
                    return self.decimal_calc("/", &lhs, &rhs, &places, mode);
                }
                let scoped_receiver = self.scoped_receiver(receiver)?;
                if scoped_receiver.is_none() && matches!(receiver.as_ref(), Expr::MethodCall { .. })
                {
                    if let Some(r) = self.try_emit_generic_factory(expr) {
                        return r;
                    }
                    if let Some(r) = self.try_emit_const_query(expr) {
                        return r;
                    }
                }
                if let Expr::Variable { name, .. } = receiver.as_ref() {
                    if name == "Json" && method == "encode" {
                        return self.emit_json_encode(&args[0]);
                    }
                    if name == "Json" && method == "decode" {
                        return self.emit_json_decode(type_args, args);
                    }
                    if name == "Json" && method == "peekDecodeOk" {
                        return self.emit_json_peek_decode_ok();
                    }
                    if name == "console" && method == "log" {
                        return self.emit_console_log(args);
                    }
                    if name == "console" {
                        return Err(format!(
                            "console.{method} は未対応です。組み込みは console.log(...) のみです（import 不要）"
                        ));
                    }
                    if name == "Http" && method == "serve" {
                        return self.emit_http_serve(args);
                    }
                    if name == "Http" && method == "parseQuery" {
                        return self.emit_http_parse_query(args);
                    }
                    if name == "Http" && method == "get" {
                        return self.emit_http_get(args);
                    }
                    if name == "Http" {
                        return Err(format!(
                            "Http.{method} は未対応です。組み込みは Http.serve / Http.parseQuery / Http.get です（import 不要）"
                        ));
                    }
                    if name == "PgConnection" {
                        if method == "open" {
                            return self.emit_pg_connection_open(args);
                        }
                        return Err(format!(
                            "PgConnection.{method} は未対応です。組み込みは PgConnection.open のみです"
                        ));
                    }
                    if name == "Kv" {
                        return match method.as_str() {
                            "set" => self.emit_kv_set(args),
                            "get" => self.emit_kv_get(args),
                            "del" => self.emit_kv_del(args),
                            _ => Err(format!(
                                "Kv.{method} は未対応です。組み込みは Kv.set / Kv.get / Kv.del のみです（import 不要）"
                            )),
                        };
                    }
                    if matches!(
                        self.param_val_types
                            .get(name)
                            .or_else(|| self.local_allocas.get(name).map(|(_, t)| t)),
                        Some(ValType::Array { .. } | ValType::Slice(_))
                    ) {
                        let (p, ty) = self.emit_expr(receiver)?;
                        return self.sequence_method(&p, &ty, method, args);
                    }
                    if let Some(ValType::Ref(t) | ValType::MutRef(t)) = self
                        .param_val_types
                        .get(name)
                        .or_else(|| self.local_allocas.get(name).map(|(_, t)| t))
                    {
                        let t = t.as_ref().clone();
                        let (p, _) = self.emit_expr(receiver)?;
                        if t == ValType::String {
                            let v = self.load_local(&p, &t);
                            return self.string_method(&v, method, args);
                        }
                        return self.sequence_method(&p, &t, method, args);
                    }
                    if self.param_val_types.get(name) == Some(&ValType::String)
                        || self
                            .local_allocas
                            .get(name)
                            .is_some_and(|(_, ty)| *ty == ValType::String)
                    {
                        let (p, _) = self.emit_expr(receiver)?;
                        return self.string_method(&p, method, args);
                    }
                    if let Some(ty) = self.param_val_types.get(name) {
                        if let Some(elem) = list_element_type_name(ty) {
                            return self.emit_user_list_method(
                                format!("%{name}"),
                                method,
                                args,
                                &elem,
                            );
                        }
                        if let Some(vt) = map_value_type_name(ty) {
                            return self.emit_user_map_method(
                                format!("%{name}"),
                                method,
                                args,
                                &vt,
                            );
                        }
                    }
                    if let Some((recv_ptr, ValType::MapInstance { value_type, .. })) =
                        self.local_allocas.get(name).cloned()
                    {
                        let recv_ptr = self.resume_pointer(recv_ptr);
                        return self.emit_user_map_method(recv_ptr, method, args, &value_type);
                    }
                    if let Some((recv_ptr, ValType::ListInstance { element_type, .. })) =
                        self.local_allocas.get(name).cloned()
                    {
                        let recv_ptr = self.resume_pointer(recv_ptr);
                        return self.emit_user_list_method(recv_ptr, method, args, &element_type);
                    }
                    if let Some((recv_ptr, ValType::PgConnectionInstance)) =
                        self.local_allocas.get(name).cloned()
                    {
                        return self.emit_user_pg_connection_method(recv_ptr, method, args);
                    }
                    if self.param_val_types.get(name) == Some(&ValType::PgConnectionInstance) {
                        return self.emit_user_pg_connection_method(
                            format!("%{name}"),
                            method,
                            args,
                        );
                    }
                    if let Some(ValType::Object(owner)) = self.param_val_types.get(name).cloned() {
                        return self.emit_instance_call(format!("%{name}"), owner, method, args);
                    }
                    if let Some((recv, ValType::Object(owner))) =
                        self.local_allocas.get(name).cloned()
                    {
                        let recv = self.resume_pointer(recv);
                        return self.emit_instance_call(recv, owner, method, args);
                    }
                    return Err(format!("未定義の変数です: {name}"));
                }
                if let Expr::Field { object, field } = receiver.as_ref() {
                    if matches!(object.as_ref(), Expr::This) && self.current_object().is_some() {
                        let (recv, fty) = self.emit_object_field(field)?;
                        if matches!(fty, ValType::Array { .. } | ValType::Slice(_)) {
                            return self.sequence_method(&recv, &fty, method, args);
                        }
                        if fty == ValType::String {
                            return self.string_method(&recv, method, args);
                        }
                        if let Some(elem) = list_element_type_name(&fty) {
                            return self.emit_user_list_method(recv, method, args, &elem);
                        }
                        if let Some(vt) = map_value_type_name(&fty) {
                            return self.emit_user_map_method(recv, method, args, &vt);
                        }
                        return match fty {
                            ValType::Object(owner) | ValType::ClassInstance(owner) => {
                                self.emit_instance_call(recv, owner, method, args)
                            }
                            _ => Err(format!("this.{field} にメソッドはありません")),
                        };
                    }
                    let (obj, obj_ty) = self.emit_expr(object)?;
                    if let ValType::View(n) = &obj_ty {
                        let (p, t) = self.view_field(&obj, n, field)?;
                        match t {
                            ValType::Slice(_) => return self.sequence_method(&p, &t, method, args),
                            ValType::Ref(t) if *t == ValType::String => {
                                let s = self.load_local(&p, &t);
                                return self.string_method(&s, method, args);
                            }
                            ValType::Ref(t) if matches!(*t, ValType::Array { .. }) => {
                                return self.sequence_method(&p, &t, method, args);
                            }
                            _ => return Err("view フィールドのメソッドがありません".into()),
                        }
                    }
                    let obj_ty = match obj_ty {
                        ValType::Ref(t) | ValType::MutRef(t) => *t,
                        t => t,
                    };
                    if let ValType::Struct(struct_name) = obj_ty {
                        let (recv, fty) = self.emit_struct_field_load(&struct_name, &obj, field)?;
                        if matches!(fty, ValType::Array { .. } | ValType::Slice(_)) {
                            return self.sequence_method(&recv, &fty, method, args);
                        }
                        if fty == ValType::String {
                            return self.string_method(&recv, method, args);
                        }
                        if let Some(elem) = list_element_type_name(&fty) {
                            return self.emit_user_list_method(recv, method, args, &elem);
                        }
                        if let Some(vt) = map_value_type_name(&fty) {
                            return self.emit_user_map_method(recv, method, args, &vt);
                        }
                    }
                }
                let (recv_ptr, recv_class) = match receiver.as_ref() {
                    Expr::MethodCall { .. } => {
                        if let Some(resolved) = scoped_receiver {
                            resolved
                        } else {
                            let (p, ty) = self.emit_expr(receiver)?;
                            if matches!(ty, ValType::Array { .. } | ValType::Slice(_)) {
                                return self.sequence_method(&p, &ty, method, args);
                            }
                            if let ValType::Ref(t) | ValType::MutRef(t) = &ty {
                                if **t == ValType::String {
                                    let text = self.load_local(&p, t);
                                    return self.string_method(&text, method, args);
                                }
                                if matches!(**t, ValType::Array { .. }) {
                                    return self.sequence_method(&p, t, method, args);
                                }
                            }
                            if ty == ValType::String {
                                return self.string_method(&p, method, args);
                            }
                            if let Some(elem)=list_element_type_name(&ty){return self.emit_user_list_method(p,method,args,&elem);}
                            if let Some(vt)=map_value_type_name(&ty){return self.emit_user_map_method(p,method,args,&vt);}
                            if let ValType::Object(owner) = ty {
                                return self.emit_instance_call(p, owner, method, args);
                            }
                            let ValType::ClassInstance(c) = ty else {
                                return Err(
                                    "メソッドチェインの受け手はクラスインスタンスである必要があります"
                                        .to_string(),
                                );
                            };
                            (p, c)
                        }
                    }
                    Expr::This => {
                        let class_name = self
                            .method_ctx
                            .as_ref()
                            .ok_or_else(|| {
                                "メソッド呼び出しはクラスメソッド内のみです".to_string()
                            })?
                            .class_name
                            .clone();
                        ("%this".to_string(), class_name)
                    }
                    Expr::Field { object, field } => {
                        let (p, ty) = self.emit_field_ptr(object, field)?;
                        let ValType::ClassInstance(c) = ty else {
                            return Err(
                                "this.フィールド はクラス型である必要があります（メソッド呼び出し用）"
                                    .to_string(),
                            );
                        };
                        (p, c)
                    }
                    _ => match self.emit_expr(receiver)? {
                        (p, ValType::Object(owner)) => (p, owner),
                        _ => return Err(
                            "メソッド呼び出しのレシーバが不正です（this または this.フィールド.method() を想定）"
                                .to_string(),
                        ),
                    },
                };
                self.emit_instance_call(recv_ptr, recv_class, method, args)
            }
            Expr::Binary { op, left, right } => self.emit_binary(op, left, right),
            Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } => self.emit_ternary(cond, then_expr, else_expr),
            Expr::Call { callee, args } if matches!(callee.as_str(), "decimal" | "#decimal") => {
                self.decimal_cast(callee, &args[0])
            }
            Expr::Call { callee, args }
                if Numeric::named(callee).is_some()
                    || matches!(callee.as_str(), "#neg" | "#not") =>
            {
                self.numeric_call(callee, &args[0])
            }
            Expr::Call { callee, args } if naxus_syntax::reference_operation(callee) => {
                self.reference_op(callee, args)
            }
            Expr::Call { callee, args } if callee == "cByteAt" => {
                let (data, _) = self.emit_expr(&args[0])?;
                let (i, _) = self.emit_expr(&args[1])?;
                let p = self.fresh_tmp();
                let byte = self.fresh_tmp();
                self.emit_line(format!("  {p} = getelementptr i8, ptr {data}, i64 {i}"));
                self.emit_line(format!("  {byte} = load i8, ptr {p}, align 1"));
                Ok((byte, Numeric::U8.ty()))
            }
            Expr::Call { callee, args }
                if matches!(callee.as_str(), "cCopy" | "cCopyOwned" | "cCopyBytes") =>
            {
                self.c_copy(args)
            }
            Expr::Call { callee, args } => self.emit_extern_call(callee, args),
            Expr::Assign { name, value } => self.emit_assign(name, value),
        }
    }

    fn emit_ternary(
        &mut self,
        cond: &Expr,
        then_expr: &Expr,
        else_expr: &Expr,
    ) -> Result<(String, ValType), String> {
        let cmp = self.emit_condition_i1(cond)?;
        let then_label = self.fresh_label("then");
        let else_label = self.fresh_label("else");
        let merge_label = self.fresh_label("ifcont");
        self.emit_line(format!(
            "  br i1 {cmp}, label %{then_label}, label %{else_label}"
        ));
        let mark = self.temp_mark();
        self.start_block(then_label.clone());
        let (then_val, val_ty) = self.emit_branch_value(then_expr)?;
        let then_temps = self.branch_temps(mark);
        let then_label = self.blocks[self.cur_block].label.clone();
        self.emit_line(format!("  br label %{merge_label}"));
        self.start_block(else_label.clone());
        let (else_val, else_ty) = self.emit_branch_value(else_expr)?;
        let else_temps = self.branch_temps(mark);
        let else_label = self.blocks[self.cur_block].label.clone();
        if val_ty != else_ty {
            return Err("三項演算子の両分支の型が一致しません".to_string());
        }
        self.emit_line(format!("  br label %{merge_label}"));
        self.start_block(merge_label.clone());
        self.merge_temps(then_temps, &then_label, &else_label);
        self.merge_temps(else_temps, &else_label, &then_label);
        let phi = self.fresh_tmp();
        match val_ty {
            ValType::Double => {
                self.emit_line(format!(
                    "  {phi} = phi double [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]"
                ));
            }
            ValType::Array { .. }
            | ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_)
            | ValType::Tag(_)
            | ValType::Int
            | ValType::Number(_) => {
                self.emit_line(format!(
                    "  {phi} = phi {} [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]",
                    llvm_val_type(&val_ty)
                ));
            }
            ValType::Bool => {
                self.emit_line(format!(
                    "  {phi} = phi i8 [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]"
                ));
            }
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
            | ValType::PgConnectionInstance => {
                self.emit_line(format!(
                    "  {phi} = phi ptr [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]"
                ));
            }
            ValType::Struct(_) => {
                return Err("三項演算子に struct は使えません（MVP）".to_string());
            }
            ValType::Nullable(_) => {
                return Err("三項演算子に nullable は使えません（MVP）".to_string());
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("三項演算子に匿名 struct / void は使えません".to_string());
            }
        }
        Ok((phi, val_ty))
    }

    fn emit_binary(
        &mut self,
        op: &str,
        left: &Expr,
        right: &Expr,
    ) -> Result<(String, ValType), String> {
        if matches!(op, "==" | "!=") && (matches!(left, Expr::Null) || matches!(right, Expr::Null))
        {
            let value = if matches!(left, Expr::Null) {
                right
            } else {
                left
            };
            if let Some((tag, ty)) = self.emit_nullable_tag_expr(value)? {
                return self.emit_nullable_null_compare(op, &tag, &ty);
            }
            let (ptr, ty) = self.emit_expr(value)?;
            if matches!(ty, ValType::Ptr(_)) {
                return self.emit_nullable_null_compare(op, &ptr, &ValType::Native);
            }
            let tag = self.nullable_compare_operand(&ptr, &ty);
            return self.emit_nullable_null_compare(op, &tag, &ty);
        }
        let (lhs, lt) = self.emit_expr(left)?;
        let (rhs, rt) = self.emit_expr(right)?;
        if lt == ValType::Decimal && rt == lt {
            return self.decimal_binary(op, &lhs, &rhs);
        }
        if op == "+" && lt == ValType::String && rt == ValType::String {
            let result = self.fresh_tmp();
            self.emit_line(format!(
                "  {result} = call ptr @naxus_string_concat(ptr {lhs}, ptr {rhs})"
            ));
            self.require_allocation(&result)?;
            return Ok((result, ValType::String));
        }
        if matches!(op, "==" | "!=") && lt == ValType::String && rt == ValType::String {
            let eq = self.fresh_tmp();
            self.emit_line(format!(
                "  {eq} = call double @naxus_string_eq(ptr {lhs}, ptr {rhs})"
            ));
            if op == "==" {
                return Ok((eq, ValType::Double));
            }
            let one = self.fresh_tmp();
            self.emit_line(format!("  {one} = fadd double 0.0, 1.0"));
            let tmp = self.fresh_tmp();
            self.emit_line(format!("  {tmp} = fsub double {one}, {eq}"));
            return Ok((tmp, ValType::Double));
        }
        if matches!(lt, ValType::Bool | ValType::Tag(_)) && rt == lt {
            if !matches!(op, "==" | "!=") {
                return Err("boolean では == と != のみ使えます".to_string());
            }
            let cmp = self.fresh_tmp();
            let pred = if op == "==" { "eq" } else { "ne" };
            self.emit_line(format!(
                "  {cmp} = icmp {pred} {} {lhs}, {rhs}",
                llvm_val_type(&lt)
            ));
            let out = self.fresh_tmp();
            self.emit_line(format!("  {out} = zext i1 {cmp} to i8"));
            return Ok((out, ValType::Bool));
        }
        if let (Some(a), Some(b)) = (lt.numeric(), rt.numeric()) {
            if a != Numeric::F64 {
                return self.numeric_binary(op, a, &lhs, b, &rhs);
            }
        }
        if let Some(pred) = fcmp_predicate(op) {
            let cmp = self.fresh_tmp();
            self.emit_line(format!("  {cmp} = fcmp {pred} double {lhs}, {rhs}"));
            let tmp = self.fresh_tmp();
            self.emit_line(format!("  {tmp} = uitofp i1 {cmp} to double"));
            return Ok((tmp, ValType::Double));
        }
        let inst = match op {
            "+" => "fadd",
            "-" => "fsub",
            "*" => "fmul",
            "/" => "fdiv",
            _ => return Err("未対応の二項演算子です".to_string()),
        };
        let tmp = self.fresh_tmp();
        self.emit_line(format!("  {tmp} = {inst} double {lhs}, {rhs}"));
        Ok((tmp, ValType::Double))
    }

    fn emit_json_encode(&mut self, arg: &Expr) -> Result<(String, ValType), String> {
        let (value, ty) = self.emit_expr(arg)?;
        let (name, list) = match ty {
            ValType::Struct(n) => (n, 0),
            ValType::ListInstance { element_type, .. } => (element_type, 1),
            _ => return Err("Json.encode には struct または List<struct> が必要です".into()),
        };
        let fields = &self.di.unwrap().structs[&name].fields;
        let count = fields.len();
        let schema = self.fresh_tmp();
        self.entry_allocas.push(format!(
            "  {schema} = alloca [{count} x %Naxus.JsonField], align 8"
        ));
        for (i, f) in fields.iter().enumerate() {
            let key = intern_string_literal(self.string_literals, &f.name);
            let kind = match f.type_name.as_str() {
                "string" | "decimal" => 0,
                "int" => 1,
                "double" => 2,
                "boolean" => 3,
                _ => return Err("Json.encode のフィールド型が不正です".into()),
            };
            let slot = self.fresh_tmp();
            self.emit_line(format!(
                "  {slot} = getelementptr %Naxus.JsonField, ptr {schema}, i64 {i}"
            ));
            self.emit_line(format!("  store %Naxus.JsonField {{ ptr @naxus.str.{key}, i64 ptrtoint (ptr getelementptr (%{name}, ptr null, i32 0, i32 {i}) to i64), i32 {kind} }}, ptr {slot}"));
        }
        let out = self.fresh_tmp();
        self.emit_line(format!("  {out} = call ptr @naxus_json_encode(ptr {value}, i32 {list}, ptr {schema}, i64 {count})"));
        Ok((out, ValType::String))
    }

    fn emit_json_decode(
        &mut self,
        type_args: &[String],
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        let st = type_args
            .first()
            .ok_or_else(|| "Json.decode の型引数がありません".to_string())?;
        let (body, body_ty) = self.emit_expr(&args[0])?;
        if body_ty != ValType::String {
            return Err("Json.decode の引数は string です".to_string());
        }
        if let Some(element) = naxus_syntax::json_list_element(st) {
            let sym = crate::json_ir::json_list_decode_symbol_name(&element);
            let list = self.fresh_tmp();
            self.emit_line(format!("  {list} = call ptr @{sym}(ptr {body})"));
            let bad = self.fresh_tmp();
            let flag = self.fresh_tmp();
            self.emit_line(format!("  {bad} = icmp eq ptr {list}, null"));
            self.emit_line(format!("  {flag} = zext i1 {bad} to i8"));
            self.last_json_decode_ok = Some(flag);
            return Ok((
                list,
                ValType::ListInstance {
                    element_type: element,
                    anon_element: None,
                },
            ));
        }
        let tmp = self.struct_destination(st);
        let sym = crate::json_ir::decode_symbol_name(st);
        let ok_tmp = self.fresh_tmp();
        self.emit_line(format!(
            "  {ok_tmp} = call i8 @{sym}(ptr {body}, ptr {tmp})"
        ));
        self.last_json_decode_ok = Some(ok_tmp);
        Ok((tmp, ValType::Struct(st.clone())))
    }

    fn emit_json_peek_decode_ok(&mut self) -> Result<(String, ValType), String> {
        let raw = self.last_json_decode_ok.clone().ok_or_else(|| {
            "Json.peekDecodeOk() は直前の Json.decode の直後にだけ使えます".to_string()
        })?;
        let cmp = self.fresh_tmp();
        self.emit_line(format!("  {cmp} = icmp eq i8 {raw}, 0"));
        let out = self.fresh_tmp();
        self.emit_line(format!("  {out} = zext i1 {cmp} to i8"));
        Ok((out, ValType::Bool))
    }

    fn declare_nullable_local(
        &mut self,
        name: &str,
        inner: &ValType,
        init: &str,
    ) -> Result<(), String> {
        match inner {
            ValType::String | ValType::Decimal => {
                let init = self.owned_string(init);
                let ptr = self.fresh_tmp();
                self.entry_allocas
                    .push(format!("  {ptr} = alloca ptr, align 8"));
                self.emit_line(format!("  store ptr {init}, ptr {ptr}, align 8"));
                self.own_string_slot(name, &ptr);
                self.local_allocas.insert(
                    name.to_string(),
                    (ptr, ValType::Nullable(Box::new(inner.clone()))),
                );
            }
            ValType::Struct(struct_name) => {
                self.take_temp(init);
                self.track_owner(name, init, ValType::Struct(struct_name.clone()));
                self.local_allocas.insert(
                    name.to_string(),
                    (
                        init.to_string(),
                        ValType::Nullable(Box::new(ValType::Struct(struct_name.clone()))),
                    ),
                );
            }
            ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                self.local_allocas.insert(
                    name.to_string(),
                    (init.to_string(), ValType::Nullable(Box::new(inner.clone()))),
                );
            }
            ValType::NativeHandle(_) | ValType::CStr | ValType::CBytes => {
                if matches!(inner, ValType::NativeHandle(_)) {
                    self.take_temp(init);
                    self.track_owner(name, init, inner.clone());
                }
                self.local_allocas.insert(
                    name.into(),
                    (init.into(), ValType::Nullable(Box::new(inner.clone()))),
                );
            }
            _ => return Err("この nullable 型は let に使えません".to_string()),
        }
        Ok(())
    }

    fn load_nullable_local(&mut self, ptr: &str, inner: &ValType) -> String {
        match inner {
            ValType::String | ValType::Decimal => self.load_local(ptr, &ValType::String),
            ValType::Struct(_) | ValType::NativeHandle(_) | ValType::CStr | ValType::CBytes => {
                ptr.to_string()
            }
            ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                self.load_optional_payload(ptr, inner)
            }
            _ => ptr.to_string(),
        }
    }

    fn nullable_local_tag(&mut self, ptr: &str, inner: &ValType) -> String {
        match inner {
            ValType::String | ValType::Decimal => self.load_local(ptr, &ValType::String),
            ValType::Struct(_) | ValType::NativeHandle(_) | ValType::CStr | ValType::CBytes => {
                ptr.to_string()
            }
            _ => {
                let field = self.fresh_tmp();
                let tag = self.fresh_tmp();
                let llvm = optional_payload(inner);
                self.emit_line(format!(
                    "  {field} = getelementptr {{ i8, {llvm} }}, ptr {ptr}, i32 0, i32 0"
                ));
                self.emit_line(format!("  {tag} = load i8, ptr {field}, align 1"));
                tag
            }
        }
    }

    fn nullable_compare_operand(&mut self, ptr: &str, ty: &ValType) -> String {
        match ty {
            ValType::Nullable(inner)
                if matches!(
                    inner.as_ref(),
                    ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool
                ) =>
            {
                self.nullable_local_tag(ptr, inner)
            }
            _ => ptr.to_string(),
        }
    }

    fn load_optional_payload(&mut self, ptr: &str, inner: &ValType) -> String {
        let field = self.fresh_tmp();
        let value = self.fresh_tmp();
        let llvm = optional_payload(inner);
        self.emit_line(format!(
            "  {field} = getelementptr {{ i8, {llvm} }}, ptr {ptr}, i32 0, i32 1"
        ));
        self.emit_line(format!("  {value} = load {llvm}, ptr {field}, align 8"));
        if let ValType::Number(n) = inner {
            self.convert_number(
                &value,
                if n.float() {
                    Numeric::F64
                } else {
                    Numeric::I64
                },
                *n,
            )
        } else {
            value
        }
    }

    fn emit_nullable_tag_expr(&mut self, expr: &Expr) -> Result<Option<(String, ValType)>, String> {
        if let Expr::Variable { name, .. } = expr {
            if let Some((ptr, ValType::Nullable(inner))) = self.local_allocas.get(name).cloned() {
                let tag = self.nullable_local_tag(&ptr, inner.as_ref());
                return Ok(Some((tag, ValType::Nullable(inner))));
            }
            if let Some(fty @ ValType::Nullable(inner)) = self.param_val_types.get(name) {
                let tag = match inner.as_ref() {
                    ValType::String | ValType::Decimal => format!("%{name}"),
                    ValType::Int
                    | ValType::Number(_)
                    | ValType::Double
                    | ValType::Bool
                    | ValType::ListInstance { .. }
                    | ValType::MapInstance { .. } => format!("%{name}_tag"),
                    _ => return Ok(None),
                };
                return Ok(Some((tag, fty.clone())));
            }
        }
        let Expr::Field { object, field } = expr else {
            return Ok(None);
        };
        let (obj, obj_ty) = self.emit_expr(object)?;
        let ValType::Struct(struct_name) = obj_ty else {
            return Ok(None);
        };
        let di = self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let fty = struct_field_val_type(di, &struct_name, field)?;
        let ValType::Nullable(inner) = fty.clone() else {
            return Ok(None);
        };
        let decl = di.structs.get(&struct_name).expect("struct");
        let idx = struct_field_index(decl, field, di)?;
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr {obj}, i32 0, i32 {idx}",
            type_name(&struct_name)
        ));
        let tag = self.fresh_tmp();
        match inner.as_ref() {
            ValType::String | ValType::Decimal => {
                self.emit_line(format!("  {tag} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                self.emit_line(format!("  {tag} = load i8, ptr {gep}, align 1"));
            }
            ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                self.emit_line(format!("  {tag} = load i8, ptr {gep}, align 1"));
            }
            _ => return Ok(None),
        }
        Ok(Some((tag, fty)))
    }

    fn emit_nullable_null_compare(
        &mut self,
        op: &str,
        ptr_v: &str,
        ty: &ValType,
    ) -> Result<(String, ValType), String> {
        let inner = match ty {
            ValType::Native => ty,
            ValType::Nullable(inner) => inner.as_ref(),
            _ => return Err("null と比較できるのは native / nullable 型のみです".to_string()),
        };
        let cmp = self.fresh_tmp();
        let pred = if op == "==" { "eq" } else { "ne" };
        match inner {
            ValType::Decimal
            | ValType::String
            | ValType::Native
            | ValType::Struct(_)
            | ValType::NativeHandle(_)
            | ValType::CStr
            | ValType::CBytes => {
                self.emit_line(format!("  {cmp} = icmp {pred} ptr {ptr_v}, null"));
            }
            ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                self.emit_line(format!("  {cmp} = icmp {pred} i8 {ptr_v}, 0"));
            }
            ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                self.emit_line(format!("  {cmp} = icmp {pred} i8 {ptr_v}, 0"));
            }
            _ => {
                return Err("null 比較は nullable プリミティブのみ対応です".to_string());
            }
        }
        let out = self.fresh_tmp();
        self.emit_line(format!("  {out} = zext i1 {cmp} to i8"));
        Ok((out, ValType::Bool))
    }

    fn emit_condition_i1(&mut self, cond: &Expr) -> Result<String, String> {
        let mark = self.temp_mark();
        let (v, ty) = self.emit_expr(cond)?;
        let cmp = self.fresh_tmp();
        match ty {
            ValType::Bool => {
                self.emit_line(format!("  {cmp} = icmp ne i8 {v}, 0"));
            }
            ValType::Number(n) if n.float() => {
                self.emit_line(format!("  {cmp} = fcmp one float {v}, 0.0"))
            }
            ValType::Number(n) => {
                self.emit_line(format!("  {cmp} = icmp ne {} {v}, 0", numeric::llvm(n)))
            }
            ValType::Int => {
                self.emit_line(format!("  {cmp} = icmp ne i64 {v}, 0"));
            }
            ValType::Double => {
                self.emit_line(format!(
                    "  {cmp} = fcmp one double {v}, {}",
                    format_float(0.0)
                ));
            }
            _ => {
                return Err("条件式は double / int / boolean である必要があります".to_string());
            }
        }
        self.finish_temps(mark);
        Ok(cmp)
    }

    fn emit_assign(&mut self, name: &str, value: &Expr) -> Result<(String, ValType), String> {
        if name == "this" {
            return Err("this への代入はできません".to_string());
        }
        if self.param_names.contains_key(name) && !self.local_allocas.contains_key(name) {
            return Err("引数への代入はできません".to_string());
        }
        let (ptr, ty) = self.local_allocas.get(name).cloned().ok_or_else(|| {
            format!("代入先の変数がありません（先に let {name} = … で宣言してください）")
        })?;
        let (v, vt) = self.emit_expr(value)?;
        if vt != ty {
            return Err(format!("変数 {name} への代入の型が一致しません"));
        }
        if matches!(ty, ValType::String | ValType::Decimal) {
            // Keep the previous value alive through the entire expression,
            // including earlier arguments and self-assignment.
            let old = self.load_local(&ptr, &ty);
            self.own_temp(&old, &ty);
            let new = self.owned_string(&v);
            self.emit_line(format!("  store ptr {new}, ptr {ptr}, align 8"));
            return Ok((new, vt));
        }
        if matches!(
            ty,
            ValType::Struct(_) | ValType::MapInstance { .. } | ValType::ListInstance { .. }
        ) {
            return Err("所有値の再代入には対応していません".into());
        }
        self.store_val(&ptr, ty, &v)?;
        Ok((v, vt))
    }

    fn emit_new_map(
        &mut self,
        type_args: &[String],
        entries: &[(Expr, Expr)],
        arena: Option<String>,
    ) -> Result<(String, ValType), String> {
        if type_args.len() != 2 {
            return Err("new Map は型引数 2 個が必要です".to_string());
        }
        collection::emit_new_map(
            self,
            type_args[0].clone(),
            type_args[1].clone(),
            entries,
            arena,
        )
    }

    fn emit_user_map_method(
        &mut self,
        recv_ptr: String,
        method: &str,
        args: &[Expr],
        value_type: &str,
    ) -> Result<(String, ValType), String> {
        collection::emit_map_method(self, &recv_ptr, method, args, value_type)
    }

    fn emit_user_list_method(
        &mut self,
        recv_ptr: String,
        method: &str,
        args: &[Expr],
        element_type: &str,
    ) -> Result<(String, ValType), String> {
        collection::emit_list_method(self, &recv_ptr, method, args, element_type)
    }

    fn emit_extern_call(
        &mut self,
        callee: &str,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        let di = self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let func = di
            .extern_fns
            .get(callee)
            .ok_or_else(|| format!("未定義の extern 関数です: {callee}"))?;
        if func.c_abi {
            return self.c_call(func, args);
        }
        let param_tys = extern_param_types(di, func).map_err(|d| d.to_string())?;
        let ret_ty = extern_return_type(di, func).map_err(|d| d.to_string())?;
        let mut arg_vals = Vec::new();
        let destination = if let ValType::Array { element, len } = ret_ty {
            let out = self.array_destination(element, len);
            self.emit_line(format!(
                "  call void @llvm.memset.p0.i64(ptr {out}, i8 0, i64 {len}, i1 false)"
            ));
            arg_vals.push(format!("ptr {out}, i64 {len}"));
            Some(out)
        } else {
            None
        };
        for (arg, p) in args.iter().zip(&func.params) {
            let expected = param_tys
                .get(&p.name)
                .ok_or_else(|| format!("内部エラー: 仮引数型がありません: {}", p.name))?;
            let (v, got) = self.emit_expr(arg)?;
            if !method_arg_assignable(expected, &got) {
                return Err(format!("引数 `{}` の型が合いません（codegen）", p.name));
            }
            if matches!(expected, ValType::Slice(_)) {
                let (base, len, _) = self.sequence_parts(&v, expected);
                arg_vals.push(format!("ptr {base}, i64 {len}"));
            } else {
                let llvm = llvm_val_type(expected);
                arg_vals.push(format!("{llvm} {v}"));
            }
        }
        if let Some(out) = destination {
            self.emit_line(format!("  call void @{callee}({})", arg_vals.join(", ")));
            return Ok((out, ret_ty));
        }
        let ret_llvm = llvm_val_type(&ret_ty);
        if matches!(ret_ty, ValType::Void) {
            self.emit_line(format!("  call void @{callee}({})", arg_vals.join(", ")));
            return Ok(("0".to_string(), ValType::Void));
        }
        let tmp = self.fresh_tmp();
        self.emit_line(format!(
            "  {tmp} = call {ret_llvm} @{callee}({})",
            arg_vals.join(", ")
        ));
        if matches!(ret_ty, ValType::ListInstance { .. }) {
            self.require_allocation(&tmp)?;
            self.own_temp(&tmp, &ret_ty);
        }
        if ret_ty == ValType::String && callee == "naxus_json_quote" {
            self.require_allocation(&tmp)?;
        }
        // A handle-backed string view may be invalidated by the very next
        // argument of an enclosing call. Snapshot it before evaluating that.
        if ret_ty == ValType::String
            && param_tys
                .values()
                .any(|t| matches!(t, ValType::NativeHandle(_)))
        {
            let copy = self.fresh_tmp();
            self.emit_line(format!("  {copy} = call ptr @naxus_string_dup(ptr {tmp})"));
            self.own_temp(&copy, &ret_ty);
            return Ok((copy, ret_ty));
        }
        Ok((tmp, ret_ty))
    }
}

fn emit_builtin_map_method(
    di: &ResolvedDi,
    method: &naxus_syntax::ast::MethodDecl,
) -> Result<String, String> {
    let return_type = method_return_type(di, "Map", &method.name).map_err(|d| d.to_string())?;
    let param_types = method_param_types(di, method).map_err(|d| d.to_string())?;
    let ret_llvm = llvm_val_type(&return_type);
    let sym = method_symbol("Map", &method.name);
    let mut s = format!("define {ret_llvm} @{sym}(ptr %this");
    for p in &method.params {
        let ty = param_types
            .get(&p.name)
            .ok_or_else(|| format!("内部エラー: 仮引数型がありません: {}", p.name))?;
        let llvm = llvm_val_type(ty);
        s.push_str(&format!(", {llvm} %{}", p.name));
    }
    s.push_str(") {\nentry:\n");
    match method.name.as_str() {
        "setString" => {
            s.push_str("  call double @naxus_map_set_string(ptr %this, ptr %key, ptr %v)\n");
            s.push_str("  ret double 0.0\n");
        }
        "getString" => {
            s.push_str("  %raw = call ptr @naxus_map_get_string(ptr %this, ptr %key)\n");
            s.push_str("  %dup = call ptr @naxus_string_dup(ptr %raw)\n  ret ptr %dup\n");
        }
        "setPoint" => {
            s.push_str("  call double @naxus_map_set_point(ptr %this, ptr %key, ptr %p)\n");
            s.push_str("  ret double 0.0\n");
        }
        "getPointInto" => {
            s.push_str("  call double @naxus_map_get_point_into(ptr %this, ptr %key, ptr %dest)\n");
            s.push_str("  ret double 0.0\n");
        }
        "getInt" => {
            s.push_str("  %n = call i64 @naxus_map_get_int(ptr %this, ptr %key)\n");
            s.push_str("  ret i64 %n\n");
        }
        other => {
            return Err(format!("組み込み Map.{other} は未実装です"));
        }
    }
    s.push_str("}\n");
    Ok(s)
}

fn list_element_type_name(ty: &ValType) -> Option<String> {
    match ty {
        ValType::ListInstance { element_type, .. } => Some(element_type.clone()),
        ValType::Nullable(inner) => list_element_type_name(inner.as_ref()),
        _ => None,
    }
}

fn map_value_type_name(ty: &ValType) -> Option<String> {
    match ty {
        ValType::MapInstance { value_type, .. } => Some(value_type.clone()),
        ValType::Nullable(inner) => map_value_type_name(inner.as_ref()),
        _ => None,
    }
}

fn class_field_val_type(ty: &str) -> ValType {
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

fn llvm_val_type(ty: &ValType) -> &'static str {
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

fn icmp_predicate(op: &str) -> Option<&'static str> {
    match op {
        "==" => Some("eq"),
        "!=" => Some("ne"),
        "<" => Some("slt"),
        ">" => Some("sgt"),
        "<=" => Some("sle"),
        ">=" => Some("sge"),
        _ => None,
    }
}

fn intern_string_literal(pool: &mut Vec<String>, s: &str) -> usize {
    if let Some(i) = pool.iter().position(|x| x == s) {
        return i;
    }
    pool.push(s.to_string());
    pool.len() - 1
}

fn emit_string_literals(
    out: &mut String,
    literals: &[String],
    live: &std::collections::HashSet<&str>,
) {
    for (i, lit) in literals.iter().enumerate() {
        if !live.contains(format!("naxus.str.{i}").as_str()) {
            continue;
        }
        let escaped = llvm_escape_c_string(lit);
        let n = lit.len();
        let buf = n + 1;
        out.push_str(&format!(
            "@.naxus.str.{i}.data = private unnamed_addr constant [{buf} x i8] c\"{escaped}\\00\", align 1\n"
        ));
        out.push_str(&format!(
            "@naxus.str.{i} = private constant %Naxus.String {{ ptr getelementptr inbounds ([{buf} x i8], ptr @.naxus.str.{i}.data, i32 0, i32 0), i64 {n} }}\n",
        ));
    }
    if !literals.is_empty() {
        out.push('\n');
    }
}

fn llvm_escape_c_string(s: &str) -> String {
    let mut out = String::new();
    for b in s.bytes() {
        match b {
            b'\\' => out.push_str("\\5C"),
            b'"' => out.push_str("\\22"),
            b'\n' => out.push_str("\\0A"),
            b'\r' => out.push_str("\\0D"),
            b'\t' => out.push_str("\\09"),
            32..=126 => out.push(b as char),
            _ => out.push_str(&format!("\\{:02X}", b)),
        }
    }
    out
}

fn type_name_mangled(class: &str) -> String {
    type_name(class)
}

fn fcmp_predicate(op: &str) -> Option<&'static str> {
    match op {
        "<" => Some("olt"),
        ">" => Some("ogt"),
        "<=" => Some("ole"),
        ">=" => Some("oge"),
        "==" => Some("oeq"),
        "!=" => Some("one"),
        _ => None,
    }
}

fn format_float(n: f64) -> String {
    if !n.is_finite() {
        return "0.000000e+00".to_string();
    }
    let s = format!("{:.6e}", n);
    let (mant, exp) = s.split_once('e').unwrap_or((&s, "0"));
    let sign = if exp.starts_with('-') { "" } else { "+" };
    format!("{mant}e{sign}{exp}")
}
