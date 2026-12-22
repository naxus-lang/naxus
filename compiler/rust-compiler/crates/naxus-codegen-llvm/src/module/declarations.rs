use super::super::*;

pub(super) fn emit(
    checked: &CheckedProgram,
    di: &ResolvedDi,
    mode: Output,
) -> Result<String, String> {
    let mut out = String::from("; ModuleID = 'naxus'\nsource_filename = \"naxus\"\n\n");
    out.push_str(mode.header()?);
    if mode.host()
        && !matches!(
            method_return_type(di, &di.entry_class, &di.entry_method).map_err(|e| e.to_string())?,
            ValType::Double
        )
    {
        return Err("host/baremetal の App.run() は double を返してください".into());
    }
    mode.validate(di)?;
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
    for item in &checked.source().items {
        if let TopLevel::Function(f) = item {
            if f.is_extern && !LINKED_IN_RT.contains(&f.name.as_str()) {
                let declaration = emit_declare_extern_fn(di, f)?;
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
    if entry::enabled(di) {
        out.push_str("%Naxus.State = type { i32, ptr, ptr, double, ptr }\n");
    }
    Ok(out)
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
