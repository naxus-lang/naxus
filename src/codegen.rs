//! LLVM IR をテキストで生成（inkwell / ランタイム LLVM リンクなし）。

use std::collections::HashMap;

mod scopes;
use scopes::{emitted_providers, ScopeFrame, APP_SCOPE};

use naxus_syntax::ast::{
    Block, ClassDecl, Expr, FunctionAst, Program, Stmt, StructDecl, TopLevel,
};
use naxus_syntax::di::{provider_order, resolve, ResolvedDi};
use naxus_syntax::synthetic_http_handle_method;
use naxus_syntax::layout::arena_layout;
use naxus_syntax::{
    check, entry_run_return_type, extern_param_types, extern_return_type, monomorph_struct_name,
    plan_pg_many_call, is_transactional_method,
    method_param_types, method_return_type,
    method_arg_assignable, struct_field_decl_type, resolve_column_ref_on_table,
    resolve_table_handle_type, tuple_field_name,
    tuple_monomorph_name, tuple_type_name_for_val, TUPLE_BUILTIN, ValType,
};

const PG_ADAPTER_CLASS: &str = "PgAdapter";
const PG_TXN_OWNER_CLASS: &str = "Pg";
use naxus_syntax::HTTP_RESPONSE_STRUCT;

#[derive(Debug, Clone, Copy, Default)]
pub enum DiStorage {
    /// 既定: 1 回の `malloc` で DI 閉包を載せ、`run` 後に `free`。
    #[default]
    Arena,
    /// `naxus graph` で候補と判定されたときのみ `--di-stack` で選択可。
    Stack,
}

pub fn emit_module(program: &Program, storage: DiStorage) -> Result<String, String> {
    let mut di = resolve(program)?;
    check(&mut di).map_err(|d| d.to_string())?;
    let mut json_structs = crate::json_ir::collect_json_decode_structs(program);
    let pg_list_fills = crate::json_ir::collect_pg_list_fill_specs(program, &di);
    json_structs.extend(pg_list_fills.iter().cloned());

    let mut out = String::from("; ModuleID = 'naxus'\nsource_filename = \"naxus\"\n\n");
    out.push_str("declare ptr @malloc(i64)\n");
    out.push_str("declare void @free(ptr)\n");
    if !di.scope_providers.is_empty() {
        out.push_str("declare void @llvm.trap()\n");
    }
    out.push_str("declare void @naxus_console_log(double)\n");
    out.push_str("declare void @naxus_console_log_int(i64)\n");
    out.push_str("declare void @naxus_console_log_string(ptr)\n");
    out.push_str("declare void @naxus_console_log_many(i32, ptr)\n");
    out.push_str("%Naxus.String = type { ptr, i64 }\n");
    out.push_str("declare void @naxus_print_string(ptr)\n");
    out.push_str("declare ptr @naxus_string_dup(ptr)\n");
    out.push_str("declare double @naxus_http_serve(double, ptr, ptr)\n");
    out.push_str("declare i64 @naxus_http_route_param_int(ptr, ptr)\n");
    out.push_str("declare double @naxus_http_route_param_match(ptr, ptr)\n");
    out.push_str("declare double @naxus_http_route_param_match_int(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_http_route_param_string(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_http_parse_query(ptr)\n");
    out.push_str("declare ptr @naxus_http_get(ptr)\n");
    out.push_str("declare ptr @naxus_map_new()\n");
    out.push_str("declare double @naxus_kv_set(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_kv_get(ptr)\n");
    out.push_str("declare double @naxus_kv_del(ptr)\n");
    out.push_str("declare ptr @naxus_pg_connect(ptr)\n");
    out.push_str("declare double @naxus_pg_close(ptr)\n");
    out.push_str("declare double @naxus_pg_scalar(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_pg_connection_open(ptr)\n");
    out.push_str("declare double @naxus_pg_connection_scalar(ptr, ptr)\n");
    out.push_str("declare double @naxus_pg_connection_close(ptr)\n");
    out.push_str("declare double @naxus_pg_ds_open(ptr, ptr)\n");
    out.push_str("declare double @naxus_pg_ds_close(ptr)\n");
    out.push_str("declare double @naxus_pg_ds_select(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_pg_query_begin(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_pg_query_many(ptr)\n");
    out.push_str("declare ptr @naxus_pg_ds_query_json(ptr, ptr)\n");
    out.push_str("declare i64 @naxus_json_array_len(ptr)\n");
    out.push_str("declare ptr @naxus_json_array_at(ptr, i64)\n");
    out.push_str("declare ptr @naxus_list_ptr_new()\n");
    out.push_str("declare void @naxus_list_ptr_push(ptr, ptr)\n");
    out.push_str("declare i64 @naxus_list_ptr_len(ptr)\n");
    out.push_str("declare ptr @naxus_list_ptr_get(ptr, i64)\n");
    out.push_str("declare double @naxus_pg_ds_begin_request_txn(ptr)\n");
    out.push_str("declare double @naxus_pg_ds_end_request_txn(ptr, double)\n");
    out.push_str("declare double @naxus_map_set_string(ptr, ptr, ptr)\n");
    out.push_str("declare ptr @naxus_map_get_string(ptr, ptr)\n");
    out.push_str("declare double @naxus_map_set_point(ptr, ptr, ptr)\n");
    out.push_str("declare double @naxus_map_get_point_into(ptr, ptr, ptr)\n");
    out.push_str("declare double @naxus_string_eq(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_json_parse(ptr)\n");
    out.push_str("declare ptr @naxus_json_parse_value(ptr)\n");
    out.push_str("declare void @naxus_json_free(ptr)\n");
    out.push_str("declare i32 @naxus_json_object_unknown_key(ptr, ptr, i64)\n");
    out.push_str("declare ptr @naxus_json_object_field(ptr, ptr)\n");
    out.push_str("declare i32 @naxus_json_value_kind(ptr)\n");
    out.push_str("declare double @naxus_json_value_as_number(ptr)\n");
    out.push_str("declare i32 @naxus_json_value_as_bool(ptr)\n");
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
    out.push_str("declare i64 @naxus_list_int_get(ptr, i64)\n");
    out.push_str("declare i32 @naxus_json_fill_list_int(ptr, ptr)\n");
    out.push_str("declare i32 @naxus_json_fill_map_int(ptr, ptr)\n");
    out.push_str("declare double @naxus_map_set_int(ptr, ptr, i64)\n");
    out.push_str("declare i64 @naxus_map_get_int(ptr, ptr)\n");
    out.push_str("declare ptr @naxus_string_from_cstr(ptr)\n");
    out.push_str("declare i64 @strlen(ptr)\n");

    let mut string_literals: Vec<String> = Vec::new();

    const LINKED_IN_RT: &[&str] = &["naxus_string_dup"];
    for item in &program.items {
        if let TopLevel::Function(f) = item {
            if f.is_extern && !LINKED_IN_RT.contains(&f.name.as_str()) {
                out.push_str(&emit_declare_extern_fn(&di, f)?);
                out.push('\n');
            }
        }
    }

    emit_class_types(&mut out, &di)?;
    emit_struct_types(&mut out, &di)?;
    if !json_structs.is_empty() {
        crate::json_ir::emit_json_decode_functions(&mut out, &di, &json_structs)?;
        crate::json_ir::emit_json_decode_object_functions(&mut out, &di, &json_structs)?;
        out.push('\n');
    }
    if !pg_list_fills.is_empty() {
        crate::json_ir::emit_pg_list_fill_functions(&mut out, &di, &pg_list_fills)?;
        out.push('\n');
    }
    if di.structs.contains_key(HTTP_RESPONSE_STRUCT) {
        out.push_str("@naxus.http.response.scratch = private global %HttpResponse zeroinitializer\n\n");
    }
    out.push('\n');
    emit_class_methods(&mut out, &di, &mut string_literals)?;
    emit_string_literals(&mut out, &string_literals);
    out.push('\n');
    match storage {
        DiStorage::Arena => emit_bootstrap_main_arena(&mut out, &di)?,
        DiStorage::Stack => emit_bootstrap_main_stack(&mut out, &di)?,
    }
    out.push('\n');
    out.push_str(emit_lli_exit_wrapper());

    Ok(out)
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
        out.push_str(&format!("{} = type {{ ", type_name(name)));
        let mut fields: Vec<String> = Vec::new();
        for f in &st.fields {
            fields.extend(llvm_slots_for_field(f, di));
        }
        out.push_str(&fields.join(", "));
        out.push_str(" }\n");
    }
    Ok(())
}

fn llvm_struct_field_type(type_name: &str) -> &'static str {
    match type_name {
        "double" => "double",
        "int" => "i64",
        "boolean" => "i8",
        "string" => "ptr",
        _ => "ptr",
    }
}

fn llvm_slots_for_field(f: &naxus_syntax::ast::StructField, di: &ResolvedDi) -> Vec<String> {
    if f.type_name == "List" || f.type_name == "Map" {
        if f.nullable {
            return vec!["i8".to_string(), "ptr".to_string()];
        }
        return vec!["ptr".to_string()];
    }
    if f.nullable && f.type_name == "string" {
        return vec!["ptr".to_string()];
    }
    if f.nullable {
        let mut inner = llvm_slots_for_type_name(&f.type_name, di);
        inner.insert(0, "i8".to_string());
        return inner;
    }
    llvm_slots_for_type_name(&f.type_name, di)
}

fn is_column_brand_type(di: &ResolvedDi, type_name: &str) -> bool {
    di.decorator_artifacts
        .column_brands
        .contains_key(type_name)
}

fn llvm_slots_for_type_name(type_name: &str, di: &ResolvedDi) -> Vec<String> {
    if is_column_brand_type(di, type_name) {
        return vec!["i8".to_string()];
    }
    if let Some(st) = di.structs.get(type_name) {
        let mut slots = Vec::new();
        for f in &st.fields {
            slots.extend(llvm_slots_for_field(f, di));
        }
        return slots;
    }
    vec![llvm_struct_field_type(type_name).to_string()]
}

fn struct_field_val_type(di: &ResolvedDi, struct_name: &str, field: &str) -> Result<ValType, String> {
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
        let mut fields: Vec<_> = class.instance_fields.iter()
            .map(|f| if f.type_name == "double" { "double" } else { "ptr" })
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
    out: &mut String,
    di: &ResolvedDi,
    string_literals: &mut Vec<String>,
) -> Result<(), String> {
    for name in emitted_providers(di) {
        if name == "Map" {
            continue;
        }
        let class = di.classes.get(name).expect("validated");
        out.push_str(&emit_class_init(class)?);
        out.push('\n');
        for method in &class.methods {
            out.push_str(&emit_class_method(di, class, method, string_literals)?);
            out.push('\n');
        }
        if let Some(routes) = di.decorator_artifacts.http_routes.get(name) {
            if !routes.is_empty() {
                let handle = synthetic_http_handle_method(routes);
                out.push_str(&emit_class_method(di, class, &handle, string_literals)?);
                out.push('\n');
            }
        }
    }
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
            "double" => "double 0.0",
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
        method_return_type(di, &class.name, &method.name).map_err(|d| d.to_string())?;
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
        is_transactional_method(&di.decorator_artifacts, &class.name, &method.name);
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
    if emit.transactional {
        emit.emit_transactional_begin()?;
    }
    emit.emit_block(&method.body, false)?;
    if !emit.returned {
        if matches!(emit.return_type, ValType::Void) {
            emit.emit_line("  ret void".to_string());
            emit.returned = true;
        } else {
            return Err("メソッドは return で終わる必要があります".to_string());
        }
    }
    let ret_llvm = llvm_val_type(&emit.return_type);
    let mut s = format!(
        "define {ret_llvm} @{}(ptr %this",
        method_symbol(&class.name, &method.name)
    );
    for p in &method.params {
        let ty = emit
            .param_val_types
            .get(&p.name)
            .ok_or_else(|| format!("内部エラー: 仮引数型がありません: {}", p.name))?;
        match ty {
            ValType::Double => s.push_str(&format!(", double %{}", p.name)),
            ValType::Int => s.push_str(&format!(", i64 %{}", p.name)),
            ValType::Bool => s.push_str(&format!(", i8 %{}", p.name)),
            ValType::Struct(_) => s.push_str(&format!(", ptr %{}", p.name)),
            ValType::String
            | ValType::Native
            | ValType::ClassInstance(_)
            | ValType::MapInstance { .. }
            | ValType::ListInstance { .. }
            | ValType::PgConnectionInstance
            | ValType::SqlTableParam => {
                s.push_str(&format!(", ptr %{}", p.name))
            }
            ValType::Nullable(inner) if matches!(inner.as_ref(), ValType::String) => {
                s.push_str(&format!(", ptr %{}", p.name));
            }
            ValType::Nullable(inner) => match inner.as_ref() {
                ValType::Int => {
                    s.push_str(&format!(", i8 %{}_tag, i64 %{}", p.name, p.name));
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
            ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::SqlColumnParam
            | ValType::AnonStruct(_)
            | ValType::Void => {
                return Err("メソッド仮引数に DB コンパイル時専用型は使えません".to_string());
            }
        }
    }
    s.push_str(") {\n");
    s.push_str(&emit.finish_body());
    s.push_str("}\n");
    Ok(s)
}

fn emit_bootstrap_main_arena(out: &mut String, di: &ResolvedDi) -> Result<(), String> {
    let order = provider_order(&di.providers, &di.classes)?;
    let layout = arena_layout(di)?;
    let mut s = String::from("define double @__naxus_user_main() {\nentry:\n");
    s.push_str(&format!(
        "  %arena = call ptr @malloc(i64 {})\n",
        layout.total_bytes
    ));
    if !di.scope_providers.is_empty() {
        s.push_str("  %arena.failed = icmp eq ptr %arena, null\n  br i1 %arena.failed, label %arena.oom, label %arena.ready\narena.oom:\n  call void @llvm.trap()\n  unreachable\narena.ready:\n");
    }

    let mut instances: HashMap<String, String> = HashMap::new();
    for slot in &layout.slots {
        let inst = format!("%{}_inst", slot.name);
        s.push_str(&format!(
            "  {inst} = getelementptr i8, ptr %arena, i64 {}\n",
            slot.offset
        ));
        instances.insert(slot.name.clone(), inst);
    }
    emit_inits_and_run(&mut s, &order, di, &instances)?;

    s.push_str("  call void @free(ptr %arena)\n");
    s.push_str("  ret double %ret\n}\n");
    out.push_str(&s);
    Ok(())
}

fn emit_bootstrap_main_stack(out: &mut String, di: &ResolvedDi) -> Result<(), String> {
    let order = provider_order(&di.providers, &di.classes)?;
    let mut s = String::from("define double @__naxus_user_main() {\nentry:\n");
    let mut instances: HashMap<String, String> = HashMap::new();

    for class_name in &order {
        let inst = format!("%{class_name}_inst");
        s.push_str(&format!(
            "  {inst} = alloca {}, align 8\n",
            type_name(class_name)
        ));
        instances.insert(class_name.clone(), inst);
    }

    emit_inits_and_run(&mut s, &order, di, &instances)?;
    s.push_str("  ret double %ret\n}\n");
    out.push_str(&s);
    Ok(())
}

fn emit_inits_and_run(
    s: &mut String,
    order: &[String],
    di: &ResolvedDi,
    instances: &HashMap<String, String>,
) -> Result<(), String> {
    for class_name in order {
        let class = di.classes.get(class_name).expect("validated");
        let inst = instances
            .get(class_name)
            .ok_or_else(|| "インスタンスがありません".to_string())?;
        s.push_str(&init_call(class, inst, |dep| {
            instances.get(dep).cloned().ok_or_else(|| format!("DI の依存がありません: {dep}"))
        })?);
        s.push('\n');
    }
    if !di.scope_providers.is_empty() {
        scopes::emit_app_scope_table(s, di, instances)?;
    }

    if di.providers.iter().any(|p| p == PG_ADAPTER_CLASS) {
        if let Some(inst) = instances.get(PG_ADAPTER_CLASS) {
            emit_lifecycle_method_call(s, di, PG_ADAPTER_CLASS, "open", inst)?;
        }
    }

    let entry_ptr = instances
        .get(&di.entry_class)
        .ok_or_else(|| "エントリクラスのインスタンスがありません".to_string())?;
    let run_ret = method_return_type(di, &di.entry_class, &di.entry_method)
        .map_err(|d| d.to_string())?;
    let sym = method_symbol(&di.entry_class, &di.entry_method);
    match run_ret {
        ValType::Double => {
            s.push_str(&format!("  %ret = call double @{sym}(ptr {entry_ptr})\n"));
        }
        ValType::String => {
            s.push_str(&format!("  %ret_s = call ptr @{sym}(ptr {entry_ptr})\n"));
            s.push_str("  call void @naxus_print_string(ptr %ret_s)\n");
            s.push_str("  %ret = fadd double 0.0, 0.0\n");
        }
        ValType::Int | ValType::Bool => {
            return Err("App.run() の戻りは double または string である必要があります".to_string());
        }
        ValType::Struct(_) => {
            return Err("App.run() の戻りに struct は使えません（MVP）".to_string());
        }
        ValType::Native
        | ValType::ClassInstance(_)
        | ValType::MapInstance { .. }
        | ValType::ListInstance { .. }
        | ValType::PgConnectionInstance => {
            return Err("App.run() の戻りに native / Map / List / PgConnection は使えません".to_string());
        }
        ValType::Nullable(_) => {
            return Err("App.run() の戻りは double または string である必要があります".to_string());
        }
        ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::SqlTableParam
            | ValType::SqlColumnParam
            | ValType::AnonStruct(_)
            | ValType::Void => {
            return Err("App.run() の戻りは double または string である必要があります".to_string());
        }
    }

    if di.providers.iter().any(|p| p == PG_ADAPTER_CLASS) {
        if let Some(inst) = instances.get(PG_ADAPTER_CLASS) {
            emit_lifecycle_method_call(s, di, PG_ADAPTER_CLASS, "close", inst)?;
        }
    }

    Ok(())
}

fn emit_lifecycle_method_call(
    s: &mut String,
    di: &ResolvedDi,
    class_name: &str,
    method: &str,
    inst: &str,
) -> Result<(), String> {
    let ret = method_return_type(di, class_name, method).map_err(|d| d.to_string())?;
    let sym = method_symbol(class_name, method);
  let llvm = llvm_val_type(&ret);
    if matches!(ret, ValType::Void) {
        s.push_str(&format!("  call void @{sym}(ptr {inst})\n"));
    } else if matches!(ret, ValType::Double) {
        s.push_str(&format!("  call double @{sym}(ptr {inst})\n"));
    } else {
        return Err(format!(
            "bootstrap lifecycle {class_name}.{method}(): 想定外の戻り型 {llvm}"
        ));
    }
    Ok(())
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
    let ret_ty = extern_return_type(di, func).map_err(|d| d.to_string())?;
    let param_tys = extern_param_types(di, func).map_err(|d| d.to_string())?;
    let mut params = Vec::new();
    for p in &func.params {
        let ty = param_tys
            .get(&p.name)
            .ok_or_else(|| format!("内部エラー: 仮引数型がありません: {}", p.name))?;
        let llvm = llvm_val_type(ty);
        params.push(format!("{llvm}"));
    }
    Ok(format!(
        "declare {} @{}({})",
        llvm_val_type(&ret_ty),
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
}

impl<'a> FnEmit<'a> {
    fn new_fn(args: &[String], string_literals: &'a mut Vec<String>) -> Self {
        let param_val_types = args
            .iter()
            .map(|a| (a.clone(), ValType::Double))
            .collect();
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

    fn emit_transactional_begin(&mut self) -> Result<(), String> {
        if !self.transactional {
            return Ok(());
        }
        if self.txn_pg_owner.is_some() {
            return Ok(());
        }
        let (class_name, pg_idx) = {
            let ctx = self
                .method_ctx
                .as_ref()
                .ok_or_else(|| "内部エラー: transactional メソッド ctx がありません".to_string())?;
            let idx = ctx
                .fields
                .values()
                .find(|(_, ty)| ty.as_str() == PG_TXN_OWNER_CLASS)
                .map(|(index, _)| *index)
                .ok_or_else(|| {
                    format!(
                        "class {}: @Transactional には ctor 注入の {PG_TXN_OWNER_CLASS} フィールドが必要です",
                        ctx.class_name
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
        let ds_handle = self.emit_pg_ds_handle_from_pg_inst(pg_inst)?;
        self.txn_pg_owner = Some(ds_handle.clone());
        self.emit_line(format!(
            "  call double @naxus_pg_ds_begin_request_txn(ptr {ds_handle})"
        ));
        Ok(())
    }

    fn emit_transactional_end(&mut self) -> Result<(), String> {
        if !self.transactional {
            return Ok(());
        }
        let Some(ds) = self.txn_pg_owner.as_ref() else {
            return Err(
                "@Transactional を使うには DI グラフに Pg が必要です".to_string(),
            );
        };
        self.emit_line(format!(
            "  call double @naxus_pg_ds_end_request_txn(ptr {ds}, double 1.0)"
        ));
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
                out.push_str(inst);
                out.push('\n');
            }
        }
        out
    }

    fn declare_local(&mut self, name: &str, init: Option<&Expr>) -> Result<(), String> {
        if let Some(init_expr) = init {
            if let Expr::New { .. } = init_expr {
                let (v, ty) = self.emit_expr(init_expr)?;
                self.local_allocas.insert(name.to_string(), (v, ty));
                return Ok(());
            }
            if let Expr::MethodCall {
                receiver,
                method,
                type_args,
                ..
            } = init_expr
            {
                if matches!(receiver.as_ref(), Expr::Variable { name, .. } if name == "Json")
                    && method == "decode"
                    && type_args.len() == 1
                {
                    let (v, ty) = self.emit_expr(init_expr)?;
                    self.local_allocas.insert(name.to_string(), (v, ty));
                    return Ok(());
                }
                if matches!(receiver.as_ref(), Expr::Variable { name, .. } if name == "Http")
                    && method == "parseQuery"
                {
                    let (v, ty) = self.emit_expr(init_expr)?;
                    self.local_allocas.insert(name.to_string(), (v, ty));
                    return Ok(());
                }
                if matches!(receiver.as_ref(), Expr::Variable { name, .. } if name == "PgConnection")
                    && method == "open"
                {
                    let (v, ty) = self.emit_expr(init_expr)?;
                    self.local_allocas.insert(name.to_string(), (v, ty));
                    return Ok(());
                }
            }
        }
        let (init_val, ty) = if let Some(init_expr) = init {
            self.emit_expr(init_expr)?
        } else {
            (String::new(), ValType::Double)
        };
        if matches!(ty, ValType::PgConnectionInstance) {
            self.local_allocas
                .insert(name.to_string(), (init_val, ty));
            return Ok(());
        }
        let ptr = self.fresh_tmp();
        match ty {
            ValType::Double => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca double, align 8"));
            }
            ValType::Int => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca i64, align 8"));
            }
            ValType::Bool => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca i8, align 1"));
            }
            ValType::String => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca ptr, align 8"));
            }
            ValType::Struct(ref struct_name) => {
                self.entry_allocas.push(format!(
                    "  {ptr} = alloca {}, align 8",
                    type_name(struct_name)
                ));
            }
            ValType::Native | ValType::ClassInstance(_) => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca ptr, align 8"));
            }
            ValType::MapInstance { .. } => {
                return Err("内部エラー: Map は new Map<…> { … } で初期化してください".to_string());
            }
            ValType::ListInstance { .. } => {
                self.entry_allocas
                    .push(format!("  {ptr} = alloca ptr, align 8"));
            }
            ValType::PgConnectionInstance => {
                return Err("内部エラー: PgConnection は let の右辺式で直接保持します".to_string());
            }
            ValType::Nullable(_) => {
                return Err("let に nullable 型は使えません（MVP は struct フィールドのみ）".to_string());
            }
            ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::SqlTableParam
            | ValType::SqlColumnParam
            | ValType::AnonStruct(_)
            | ValType::Void => {
                return Err("DB コンパイル時専用型は let に使えません".to_string());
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
            ValType::Int => {
                self.emit_line(format!("  store i64 {val}, ptr {ptr}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  store i8 {val}, ptr {ptr}, align 1"));
            }
            ValType::String => {
                let dup = self.fresh_tmp();
                self.emit_line(format!("  {dup} = call ptr @naxus_string_dup(ptr {val})"));
                self.emit_line(format!("  store ptr {dup}, ptr {ptr}, align 8"));
            }
            ValType::Struct(struct_name) => {
                self.emit_struct_copy(ptr, val, &struct_name)?;
            }
            ValType::Native
            | ValType::ClassInstance(_)
            | ValType::MapInstance { .. }
            | ValType::ListInstance { .. }
            | ValType::PgConnectionInstance => {
                self.emit_line(format!("  store ptr {val}, ptr {ptr}, align 8"));
            }
            ValType::Nullable(_) => {
                return Err("nullable への代入は MVP 未対応です".to_string());
            }
            ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::SqlTableParam
            | ValType::SqlColumnParam
            | ValType::AnonStruct(_)
            | ValType::Void => {
                return Err("DB コンパイル時専用型は store できません".to_string());
            }
        }
        Ok(())
    }

    fn emit_struct_copy(&mut self, dest: &str, src: &str, struct_name: &str) -> Result<(), String> {
        self.emit_copy_struct_all_fields(dest, src, struct_name)
    }

    fn emit_copy_struct_all_fields(
        &mut self,
        dest: &str,
        src: &str,
        struct_name: &str,
    ) -> Result<(), String> {
        let di = (*self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?)
        .clone();
        let field_decls = di
            .structs
            .get(struct_name)
            .ok_or_else(|| format!("struct が見つかりません: {struct_name}"))?
            .fields
            .clone();
        let mut slot: u32 = 0;
        for field_decl in field_decls {
            let slot_start = slot;
            slot += llvm_slots_for_field(&field_decl, &di).len() as u32;
            if field_decl.nullable && field_decl.type_name == "string" {
                self.copy_ptr_slot(struct_name, src, dest, slot_start)?;
            } else if field_decl.nullable {
                self.copy_nullable_non_string_slot(
                    struct_name,
                    src,
                    dest,
                    slot_start,
                    &field_decl.type_name,
                )?;
            } else if field_decl.type_name == "List" || field_decl.type_name == "Map" {
                self.copy_ptr_slot_no_dup(struct_name, src, dest, slot_start)?;
            } else if di.structs.contains_key(&field_decl.type_name) {
                self.copy_embedded_struct(&di, struct_name, src, dest, slot_start, &field_decl.type_name)?;
            } else {
                self.copy_primitive_slot(
                    struct_name,
                    src,
                    dest,
                    slot_start,
                    &field_decl.type_name,
                    field_decl.type_name == "string",
                )?;
            }
        }
        Ok(())
    }

    fn copy_ptr_slot(
        &mut self,
        st_name: &str,
        src: &str,
        dest: &str,
        slot: u32,
    ) -> Result<(), String> {
        let src_gep = self.struct_field_gep(st_name, src, slot);
        let dest_gep = self.struct_field_gep(st_name, dest, slot);
        let v = self.fresh_tmp();
        self.emit_line(format!("  {v} = load ptr, ptr {src_gep}, align 8"));
        let dup = self.fresh_tmp();
        self.emit_line(format!("  {dup} = call ptr @naxus_string_dup(ptr {v})"));
        self.emit_line(format!("  store ptr {dup}, ptr {dest_gep}, align 8"));
        Ok(())
    }

    fn copy_ptr_slot_no_dup(
        &mut self,
        st_name: &str,
        src: &str,
        dest: &str,
        slot: u32,
    ) -> Result<(), String> {
        let src_gep = self.struct_field_gep(st_name, src, slot);
        let dest_gep = self.struct_field_gep(st_name, dest, slot);
        let v = self.fresh_tmp();
        self.emit_line(format!("  {v} = load ptr, ptr {src_gep}, align 8"));
        self.emit_line(format!("  store ptr {v}, ptr {dest_gep}, align 8"));
        Ok(())
    }

    fn copy_primitive_slot(
        &mut self,
        st_name: &str,
        src: &str,
        dest: &str,
        slot: u32,
        type_name: &str,
        dup_string: bool,
    ) -> Result<(), String> {
        if type_name.starts_with("Col_") {
            return Ok(());
        }
        let src_gep = self.struct_field_gep(st_name, src, slot);
        let dest_gep = self.struct_field_gep(st_name, dest, slot);
        match type_name {
            "double" => {
                let v = self.fresh_tmp();
                self.emit_line(format!("  {v} = load double, ptr {src_gep}, align 8"));
                self.emit_line(format!("  store double {v}, ptr {dest_gep}, align 8"));
            }
            "int" => {
                let v = self.fresh_tmp();
                self.emit_line(format!("  {v} = load i64, ptr {src_gep}, align 8"));
                self.emit_line(format!("  store i64 {v}, ptr {dest_gep}, align 8"));
            }
            "boolean" => {
                let v = self.fresh_tmp();
                self.emit_line(format!("  {v} = load i8, ptr {src_gep}, align 1"));
                self.emit_line(format!("  store i8 {v}, ptr {dest_gep}, align 1"));
            }
            "string" if dup_string => {
                self.copy_ptr_slot(st_name, src, dest, slot)?;
                return Ok(());
            }
            other => return Err(format!("未対応のフィールド型です: {other}")),
        }
        Ok(())
    }

    fn copy_embedded_struct(
        &mut self,
        di: &ResolvedDi,
        parent: &str,
        src: &str,
        dest: &str,
        slot_start: u32,
        nested_name: &str,
    ) -> Result<(), String> {
        let nested = di
            .structs
            .get(nested_name)
            .ok_or_else(|| format!("struct が見つかりません: {nested_name}"))?;
        let mut sub = slot_start;
        for nf in &nested.fields {
            let sub_start = sub;
            let slot_len = llvm_slots_for_field(nf, di).len() as u32;
            sub += slot_len;
            if is_column_brand_type(di, &nf.type_name) {
                continue;
            }
            if nf.nullable && nf.type_name == "string" {
                self.copy_ptr_slot(parent, src, dest, sub_start)?;
            } else if nf.nullable {
                self.copy_nullable_non_string_slot(parent, src, dest, sub_start, &nf.type_name)?;
            } else if di.structs.contains_key(&nf.type_name) {
                self.copy_embedded_struct(di, parent, src, dest, sub_start, &nf.type_name)?;
            } else {
                self.copy_primitive_slot(parent, src, dest, sub_start, &nf.type_name, nf.type_name == "string")?;
            }
        }
        Ok(())
    }

    fn copy_nullable_non_string_slot(
        &mut self,
        st_name: &str,
        src: &str,
        dest: &str,
        slot_start: u32,
        type_name: &str,
    ) -> Result<(), String> {
        let tag_src = self.struct_field_gep(st_name, src, slot_start);
        let tag_dst = self.struct_field_gep(st_name, dest, slot_start);
        let tag = self.fresh_tmp();
        self.emit_line(format!("  {tag} = load i8, ptr {tag_src}, align 1"));
        self.emit_line(format!("  store i8 {tag}, ptr {tag_dst}, align 1"));
        let val_src = self.struct_field_gep(st_name, src, slot_start + 1);
        let val_dst = self.struct_field_gep(st_name, dest, slot_start + 1);
        match type_name {
            "double" => {
                let v = self.fresh_tmp();
                self.emit_line(format!("  {v} = load double, ptr {val_src}, align 8"));
                self.emit_line(format!("  store double {v}, ptr {val_dst}, align 8"));
            }
            "int" => {
                let v = self.fresh_tmp();
                self.emit_line(format!("  {v} = load i64, ptr {val_src}, align 8"));
                self.emit_line(format!("  store i64 {v}, ptr {val_dst}, align 8"));
            }
            "boolean" => {
                let v = self.fresh_tmp();
                self.emit_line(format!("  {v} = load i8, ptr {val_src}, align 1"));
                self.emit_line(format!("  store i8 {v}, ptr {val_dst}, align 1"));
            }
            "List" | "Map" => {
                let v = self.fresh_tmp();
                self.emit_line(format!("  {v} = load ptr, ptr {val_src}, align 8"));
                self.emit_line(format!("  store ptr {v}, ptr {val_dst}, align 8"));
            }
            other => return Err(format!("未対応の nullable 型です: {other}")),
        }
        Ok(())
    }

    fn load_local(&mut self, ptr: &str, ty: &ValType) -> String {
        let tmp = self.fresh_tmp();
        match ty {
            ValType::Double => {
                self.emit_line(format!("  {tmp} = load double, ptr {ptr}, align 8"));
            }
            ValType::Int => {
                self.emit_line(format!("  {tmp} = load i64, ptr {ptr}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  {tmp} = load i8, ptr {ptr}, align 1"));
            }
            ValType::String
            | ValType::Native
            | ValType::ClassInstance(_)
            | ValType::MapInstance { .. }
            | ValType::ListInstance { .. }
            | ValType::PgConnectionInstance => {
                self.emit_line(format!("  {tmp} = load ptr, ptr {ptr}, align 8"));
            }
            ValType::Struct(_) => {
                return ptr.to_string();
            }
            ValType::Nullable(inner) if matches!(inner.as_ref(), ValType::String) => {
                self.emit_line(format!("  {tmp} = load ptr, ptr {ptr}, align 8"));
            }
            ValType::Nullable(_) => {
                return ptr.to_string();
            }
            ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::SqlTableParam
            | ValType::SqlColumnParam
            | ValType::AnonStruct(_)
            | ValType::Void => {
                return ptr.to_string();
            }
        }
        tmp
    }

    fn emit_block(&mut self, block: &Block, tail_expr_ok: bool) -> Result<Option<String>, String> {
        let mut last_val = None;
        for stmt in &block.stmts {
            if self.returned {
                break;
            }
            last_val = self.emit_stmt(stmt)?;
        }
        Ok(if tail_expr_ok { last_val } else { None })
    }

    fn emit_stmt(&mut self, stmt: &Stmt) -> Result<Option<String>, String> {
        match stmt {
            Stmt::Let { name, type_ann: _, init } => {
                self.declare_local(name, init.as_ref())?;
                Ok(None)
            }
            Stmt::SetField { field, value } => {
                let (addr, ty) = self.this_field_address(field)?;
                let (v, value_ty) = self.emit_expr(value)?;
                if ty != ValType::Double || value_ty != ValType::Double {
                    return Err(format!("this.{field} への代入は double のみです"));
                }
                self.store_val(&addr, ty, &v)?;
                Ok(None)
            }
            Stmt::WithScope { field, scope, binding, body } => {
                self.emit_with_scope(field, scope, binding, body)?;
                Ok(None)
            }
            Stmt::Return(expr) => {
                if !self.scopes.is_empty() {
                    return Err("withScope の本体では return を使えません".to_string());
                }
                let (v, _) = self.emit_expr(expr)?;
                self.emit_transactional_end()?;
                if matches!(
                    &self.return_type,
                    ValType::Struct(name) if name == HTTP_RESPONSE_STRUCT
                ) {
                    self.emit_copy_struct_fields_to_global(
                        &v,
                        HTTP_RESPONSE_STRUCT,
                        "@naxus.http.response.scratch",
                    )?;
                    self.emit_line("  ret ptr @naxus.http.response.scratch".to_string());
                } else {
                    let ret_llvm = llvm_val_type(&self.return_type);
                    self.emit_line(format!("  ret {ret_llvm} {v}"));
                }
                self.returned = true;
                Ok(None)
            }
            Stmt::Expr(expr) => Ok(Some(self.emit_expr(expr)?.0)),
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
                let _ = self.emit_expr(s)?;
            }
            self.emit_line(format!("  br label %{header}"));
        } else if cond.is_none() {
            return Ok(None); // 無条件ループの本体は必ず return する。
        }
        self.returned = false; // 条件が最初から偽なら本体は実行されない。
        self.start_block(exit_label);
        Ok(None)
    }

    fn emit_list_index(
        &mut self,
        object: &Expr,
        index: &Expr,
    ) -> Result<(String, ValType), String> {
        let (list_ptr, list_ty) = self.emit_expr(object)?;
        let (idx, idx_ty) = self.emit_expr(index)?;
        if idx_ty != ValType::Int {
            return Err("添字は int です".to_string());
        }
        let ValType::ListInstance { element_type, .. } = list_ty else {
            return Err("添字 `[]` は List に対してのみ使えます".to_string());
        };
        let tmp = self.fresh_tmp();
        match element_type.as_str() {
            "string" => {
                let raw = self.fresh_tmp();
                self.emit_line(format!(
                    "  {raw} = call ptr @naxus_list_string_get_cstr(ptr {list_ptr}, i64 {idx})"
                ));
                self.emit_line(format!("  {tmp} = call ptr @naxus_string_from_cstr(ptr {raw})"));
                Ok((tmp, ValType::String))
            }
            "int" => {
                self.emit_line(format!(
                    "  {tmp} = call i64 @naxus_list_int_get(ptr {list_ptr}, i64 {idx})"
                ));
                Ok((tmp, ValType::Int))
            }
            et => {
                let di = self
                    .di
                    .as_ref()
                    .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
                if !di.structs.contains_key(et) {
                    return Err(format!("List<{et}> の添字アクセスは未対応です"));
                }
                self.emit_line(format!(
                    "  {tmp} = call ptr @naxus_list_ptr_get(ptr {list_ptr}, i64 {idx})"
                ));
                Ok((tmp, ValType::Struct(et.to_string())))
            }
        }
    }

    fn emit_console_log(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        debug_assert!(!args.is_empty(), "check should reject empty console.log");
        for arg in args {
            let (val, ty) = self.emit_expr(arg)?;
            match ty {
                ValType::Double => {
                    self.emit_line(format!("  call void @naxus_console_log(double {val})"));
                }
                ValType::Int => {
                    self.emit_line(format!("  call void @naxus_console_log_int(i64 {val})"));
                }
                ValType::String => {
                    self.emit_line(format!("  call void @naxus_console_log_string(ptr {val})"));
                }
                _ => {
                    return Err("console.log の引数は double / int / string のみです（codegen）".to_string());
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
        let handle_sym = method_symbol(&handler_class, "handle");
        let tmp = self.fresh_tmp();
        self.emit_line(format!(
            "  {tmp} = call double @naxus_http_serve(double {port}, ptr {inst_ptr}, ptr @{handle_sym})"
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
            ValType::Double => {
                self.emit_line(format!(
                    "  {loaded} = load double, ptr {gep}, align 8"
                ));
            }
            ValType::Int => {
                self.emit_line(format!("  {loaded} = load i64, ptr {gep}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  {loaded} = load i8, ptr {gep}, align 1"));
            }
            ValType::String => {
                self.emit_line(format!("  {loaded} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Struct(name) => {
                return Ok((gep, ValType::Struct(name)));
            }
            ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                self.emit_line(format!("  {loaded} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Native | ValType::ClassInstance(_) | ValType::PgConnectionInstance => {
                return Err("struct フィールドに native / PgConnection は使えません".to_string());
            }
            ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::SqlTableParam
            | ValType::SqlColumnParam
            | ValType::AnonStruct(_)
            | ValType::Void => {
                return Err("DB コンパイル時専用型の struct フィールドはありません".to_string());
            }
            ValType::Nullable(inner) if matches!(inner.as_ref(), ValType::String) => {
                self.emit_line(format!("  {loaded} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Nullable(inner) => match inner.as_ref() {
                ValType::Int => {
                    let val_gep = self.fresh_tmp();
                    self.emit_line(format!(
                        "  {val_gep} = getelementptr {}, ptr {struct_ptr}, i32 0, i32 {}",
                        type_name(struct_name),
                        idx + 1
                    ));
                    self.emit_line(format!("  {loaded} = load i64, ptr {val_gep}, align 8"));
                }
                ValType::Double => {
                    let val_gep = self.fresh_tmp();
                    self.emit_line(format!(
                        "  {val_gep} = getelementptr {}, ptr {struct_ptr}, i32 0, i32 {}",
                        type_name(struct_name),
                        idx + 1
                    ));
                    self.emit_line(format!("  {loaded} = load double, ptr {val_gep}, align 8"));
                }
                ValType::Bool => {
                    let val_gep = self.fresh_tmp();
                    self.emit_line(format!(
                        "  {val_gep} = getelementptr {}, ptr {struct_ptr}, i32 0, i32 {}",
                        type_name(struct_name),
                        idx + 1
                    ));
                    self.emit_line(format!("  {loaded} = load i8, ptr {val_gep}, align 1"));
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

    fn emit_copy_struct_fields_to_global(
        &mut self,
        src: &str,
        struct_name: &str,
        global: &str,
    ) -> Result<(), String> {
        self.emit_copy_struct_all_fields(global, src, struct_name)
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
        if type_name == TUPLE_BUILTIN {
            if type_args.len() < 2 {
                return Err("Tuple の型引数は 2 個以上です".to_string());
            }
            let inst = tuple_monomorph_name(type_args);
            if !di.structs.contains_key(&inst) {
                return Err(format!(
                    "単態化 Tuple `{inst}` が DI にありません（check を通してください）"
                ));
            }
            return Ok(inst);
        }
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

    fn emit_tuple_lit(&mut self, elements: &[Expr]) -> Result<(String, ValType), String> {
        if elements.len() < 2 {
            return Err("タプルは 2 要素以上です".to_string());
        }
        let mut type_args = Vec::with_capacity(elements.len());
        for e in elements {
            let (_, ty) = self.emit_expr(e)?;
            type_args.push(
                tuple_type_name_for_val(&ty).map_err(|d| d.message)?,
            );
        }
        let inst = tuple_monomorph_name(&type_args);
        let di = self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        if !di.structs.contains_key(&inst) {
            return Err(format!(
                "タプル `{inst}` が DI にありません（check を通してください）"
            ));
        }
        let fields: Vec<(String, Expr)> = elements
            .iter()
            .enumerate()
            .map(|(i, e)| (tuple_field_name(i), e.clone()))
            .collect();
        self.emit_struct_lit(&inst, &fields)
    }

    fn emit_struct_lit(
        &mut self,
        st_name: &str,
        fields: &[(String, Expr)],
    ) -> Result<(String, ValType), String> {
        let di = (*self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?)
        .clone();
        let field_decls = di
            .structs
            .get(st_name)
            .ok_or_else(|| format!("struct が見つかりません: {st_name}"))?
            .fields
            .clone();
        let tmp = self.fresh_tmp();
        self.entry_allocas.push(format!(
            "  {tmp} = alloca {}, align 8",
            type_name(st_name)
        ));
        let mut slot: u32 = 0;
        for field_decl in &field_decls {
            let slot_start = slot;
            let slot_count = llvm_slots_for_field(field_decl, &di).len() as u32;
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
                Some((_, expr)) => {
                    let (v, val_ty) = self.emit_expr(expr)?;
                    self.store_struct_field_value(
                        st_name,
                        &tmp,
                        slot_start,
                        field_decl,
                        &v,
                        &val_ty,
                    )?;
                    false
                }
            };
            if write_null {
                self.store_struct_field_null(st_name, &tmp, slot_start, field_decl)?;
            }
        }
        Ok((tmp, ValType::Struct(st_name.to_string())))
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
        if field.nullable && field.type_name == "string" {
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
        if field.nullable && field.type_name == "string" {
            if *val_ty != ValType::String {
                return Err("nullable string フィールドの型が一致しません".to_string());
            }
            let gep = self.struct_field_gep(st_name, base, slot_start);
            let dup = self.fresh_tmp();
            self.emit_line(format!("  {dup} = call ptr @naxus_string_dup(ptr {v})"));
            self.emit_line(format!("  store ptr {dup}, ptr {gep}, align 8"));
            return Ok(());
        }
        if field.nullable {
            let gep_tag = self.struct_field_gep(st_name, base, slot_start);
            self.emit_line(format!("  store i8 1, ptr {gep_tag}, align 1"));
            let gep_val = self.struct_field_gep(st_name, base, slot_start + 1);
            match val_ty {
                ValType::Int => {
                    self.emit_line(format!("  store i64 {v}, ptr {gep_val}, align 8"));
                }
                ValType::Double => {
                    self.emit_line(format!("  store double {v}, ptr {gep_val}, align 8"));
                }
                ValType::Bool => {
                    self.emit_line(format!("  store i8 {v}, ptr {gep_val}, align 1"));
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
            ValType::Double => {
                self.emit_line(format!("  store double {v}, ptr {gep}, align 8"));
            }
            ValType::Int => {
                self.emit_line(format!("  store i64 {v}, ptr {gep}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  store i8 {v}, ptr {gep}, align 1"));
            }
            ValType::String => {
                let dup = self.fresh_tmp();
                self.emit_line(format!("  {dup} = call ptr @naxus_string_dup(ptr {v})"));
                self.emit_line(format!("  store ptr {dup}, ptr {gep}, align 8"));
            }
            ValType::ColumnBrand { .. } | ValType::SqlColumnParam => {
                let gep = self.struct_field_gep(st_name, base, slot_start);
                self.emit_line(format!("  store i8 0, ptr {gep}, align 1"));
                return Ok(());
            }
            ValType::Struct(nested_name) => {
                if field.type_name != *nested_name {
                    return Err(format!(
                        "フィールド {} の型が一致しません（期待 {}, 得た {nested_name}）",
                        field.name, field.type_name
                    ));
                }
                let di = (*self
                    .di
                    .as_ref()
                    .ok_or_else(|| "内部エラー: DI がありません".to_string())?)
                .clone();
                if !di.structs.contains_key(&field.type_name) {
                    return Err(format!(
                        "埋め込み struct `{}` が DI にありません",
                        field.type_name
                    ));
                }
                self.copy_embedded_struct(&di, st_name, v, base, slot_start, nested_name)?;
            }
            ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                self.emit_line(format!("  store ptr {v}, ptr {gep}, align 8"));
            }
            ValType::Native
            | ValType::ClassInstance(_)
            | ValType::PgConnectionInstance
            | ValType::Nullable(_) => {
                return Err("struct リテラルに未対応のフィールド型です".to_string());
            }
            ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::SqlTableParam
            | ValType::SqlColumnParam
            | ValType::AnonStruct(_)
            | ValType::Void => {
                return Err("struct リテラルに DB コンパイル時専用型は使えません".to_string());
            }
        }
        Ok(())
    }

    fn try_emit_pg_query_many(
        &mut self,
        select_chain: &Expr,
        args: &[Expr],
    ) -> Option<Result<(String, ValType), String>> {
        if !args.is_empty() {
            return Some(Err("many() に引数は付けられません".to_string()));
        }
        let di = self.di?;
        let catalog = &di.decorator_artifacts.table_catalog;
        let plan = match plan_pg_many_call(catalog, select_chain, args) {
            Ok(Some(p)) => p,
            Ok(None) => return None,
            Err(e) => return Some(Err(e)),
        };
        if !di.structs.contains_key(&plan.row_struct) {
            return Some(Err(format!(
                "行 struct `{}` が DI にありません（check を通してください）",
                plan.row_struct
            )));
        }
        let pg_expr = match Self::pg_receiver_from_many_chain(select_chain) {
            Some(e) => e,
            None => return None,
        };
        let (pg_inst, pg_ty) = match self.emit_expr(pg_expr) {
            Ok(v) => v,
            Err(e) => return Some(Err(e)),
        };
        if !matches!(pg_ty, ValType::ClassInstance(ref n) if n == "Pg") {
            return Some(Err(
                "from.select.many の接続は class Pg である必要があります".to_string(),
            ));
        }
        let ds_handle = match self.emit_pg_ds_handle_from_pg_inst(pg_inst) {
            Ok(h) => h,
            Err(e) => return Some(Err(e)),
        };
        let sql_id = intern_string_literal(self.string_literals, &plan.sql);
        let json_ptr = self.fresh_tmp();
        self.emit_line(format!(
            "  {json_ptr} = call ptr @naxus_pg_ds_query_json(ptr {ds_handle}, ptr @naxus.str.{sql_id})"
        ));
        let root = self.fresh_tmp();
        self.emit_line(format!(
            "  {root} = call ptr @naxus_json_parse_value(ptr {json_ptr})"
        ));
        let arr = self.fresh_tmp();
        self.emit_line(format!(
            "  {arr} = call ptr @naxus_json_value_as_array(ptr {root})"
        ));
        let fill_sym = crate::json_ir::pg_list_fill_symbol_name(&plan.row_struct);
        let list = self.fresh_tmp();
        self.emit_line(format!(
            "  {list} = call ptr @{fill_sym}(ptr {arr})"
        ));
        self.emit_line(format!("  call void @naxus_json_free(ptr {root})"));
        Some(Ok((
            list,
            ValType::ListInstance {
                element_type: plan.row_struct,
                anon_element: None,
            },
        )))
    }

    fn emit_pg_connection_open(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        if args.len() != 1 {
            return Err("PgConnection.open は 1 引数です".to_string());
        }
        let (info, _) = self.emit_expr(&args[0])?;
        let tmp = self.fresh_tmp();
        self.emit_line(format!(
            "  {tmp} = call ptr @naxus_pg_connection_open(ptr {info})"
        ));
        Ok((tmp, ValType::PgConnectionInstance))
    }

    fn emit_user_pg_connection_method(
        &mut self,
        recv_ptr: String,
        method: &str,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        let tmp = self.fresh_tmp();
        match method {
            "scalar" => {
                if args.len() != 1 {
                    return Err("PgConnection.scalar は SQL 1 引数です".to_string());
                }
                let (sql, _) = self.emit_expr(&args[0])?;
                self.emit_line(format!(
                    "  {tmp} = call double @naxus_pg_connection_scalar(ptr {recv_ptr}, ptr {sql})"
                ));
                Ok((tmp, ValType::Double))
            }
            "close" => {
                if !args.is_empty() {
                    return Err("PgConnection.close に引数は付けられません".to_string());
                }
                self.emit_line(format!(
                    "  {tmp} = call double @naxus_pg_connection_close(ptr {recv_ptr})"
                ));
                Ok((tmp, ValType::Double))
            }
            _ => Err(format!(
                "PgConnection ではメソッド {method} は使えません（scalar / close のみ）"
            )),
        }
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
        Ok((tmp, ValType::String))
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

    fn pg_handle_field_index(&self) -> Result<u32, String> {
        let di = self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let pg = di
            .classes
            .get("Pg")
            .ok_or_else(|| "内部エラー: class Pg がありません".to_string())?;
        pg.instance_fields
            .iter()
            .position(|f| f.name == "handle")
            .map(|i| i as u32)
            .or_else(|| {
                let base = pg.instance_fields.len() as u32;
                pg.ctor_params
                    .iter()
                    .position(|p| p.name == "handle")
                    .map(|i| base + i as u32)
            })
            .ok_or_else(|| "class Pg に handle: native フィールドが必要です".to_string())
    }

    fn emit_pg_ds_handle_from_pg_inst(&mut self, pg_inst: String) -> Result<String, String> {
        let idx = self.pg_handle_field_index()?;
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr {pg_inst}, i32 0, i32 {idx}",
            type_name("Pg")
        ));
        let loaded = self.fresh_tmp();
        self.emit_line(format!("  {loaded} = load ptr, ptr {gep}, align 8"));
        Ok(loaded)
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

    fn pg_receiver_from_many_chain(select_chain: &Expr) -> Option<&Expr> {
        let Expr::MethodCall {
            receiver: select_recv,
            method: select_method,
            args: select_args,
            ..
        } = select_chain
        else {
            return None;
        };
        if select_method != "select" || select_args.is_empty() {
            return None;
        }
        let Expr::MethodCall {
            receiver: from_recv,
            method: from_method,
            args: from_args,
            ..
        } = select_recv.as_ref()
        else {
            return None;
        };
        if from_method != "from" || from_args.len() != 1 {
            return None;
        }
        Some(from_recv.as_ref())
    }

    fn emit_expr(&mut self, expr: &Expr) -> Result<(String, ValType), String> {
        match expr {
            Expr::Number(n) => Ok((format_float(*n), ValType::Double)),
            Expr::Int(n) => Ok((n.to_string(), ValType::Int)),
            Expr::Bool(b) => Ok((if *b { "1" } else { "0" }.to_string(), ValType::Bool)),
            Expr::Null => Err("null リテラルは codegen 文脈がありません（check で struct 初期化に限定）".to_string()),
            Expr::String(s) => {
                let id = intern_string_literal(self.string_literals, s);
                Ok((format!("@naxus.str.{id}"), ValType::String))
            }
            Expr::This => Ok(("%this".to_string(), ValType::Native)),
            Expr::ArrayLit { .. } => {
                Err("配列リテラルは select([…]) 内のみ（単独では codegen しません）".to_string())
            }
            Expr::TupleLit { elements } => self.emit_tuple_lit(elements),
            Expr::Variable { name, span: _ } => {
                if self.param_names.contains_key(name) {
                    if name == "this" {
                        return Ok(("%this".to_string(), ValType::Native));
                    }
                    if let Some(ty) = self.param_val_types.get(name) {
                        return match ty {
                            ValType::Struct(_) | ValType::Native | ValType::ClassInstance(_) => {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::Double => Ok((format!("%{name}"), ValType::Double)),
                            ValType::Int => Ok((format!("%{name}"), ValType::Int)),
                            ValType::Bool => Ok((format!("%{name}"), ValType::Bool)),
                            ValType::String => Ok((format!("%{name}"), ValType::String)),
                            ValType::MapInstance { .. } | ValType::ListInstance { .. } => {
                                Err("メソッド仮引数に Map / List は使えません".to_string())
                            }
                            ValType::PgConnectionInstance => {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::Nullable(inner) if matches!(inner.as_ref(), ValType::String) => {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::Nullable(inner) => match inner.as_ref() {
                                ValType::Int | ValType::Double | ValType::Bool => {
                                    Ok((format!("%{name}"), ty.clone()))
                                }
                                _ => Err("メソッド仮引数の nullable struct は未対応です".to_string()),
                            },
                            ValType::SqlTableParam => Ok((format!("%{name}"), ty.clone())),
                            ValType::TableHandle { .. }
                            | ValType::ColumnBrand { .. }
                            | ValType::SqlColumnParam
                            | ValType::AnonStruct(_)
                            | ValType::Void => Err(
                                "メソッド仮引数に DB コンパイル時専用型は使えません".to_string(),
                            ),
                        };
                    }
                    return Ok((format!("%{name}"), ValType::Double));
                }
                if let Some((ptr, ty)) = self.local_allocas.get(name).cloned() {
                    match ty {
                        ValType::Struct(_)
                        | ValType::MapInstance { .. }
                        | ValType::PgConnectionInstance => Ok((ptr, ty)),
                        ValType::ListInstance { .. } => {
                            Ok((self.load_local(&ptr, &ty), ty))
                        }
                        _ => Ok((self.load_local(&ptr, &ty), ty)),
                    }
                } else if let Some(di) = self.di.as_ref() {
                    if let Some(ty) = di.imported_globals.get(name) {
                        return Ok(("0".to_string(), ty.clone()));
                    }
                    if let Some(ty) = resolve_table_handle_type(
                        &di.decorator_artifacts.table_catalog,
                        name,
                    ) {
                        return Ok(("0".to_string(), ty));
                    }
                    Err(format!("未定義の変数です: {name}"))
                } else {
                    Err(format!("未定義の変数です: {name}"))
                }
            }
            Expr::Index { object, index } => self.emit_list_index(object, index),
            Expr::Field { object, field } => {
                let (obj, obj_ty) = self.emit_expr(object)?;
                if let ValType::TableHandle { sql_table } = &obj_ty {
                    let di = self.di.as_ref().ok_or_else(|| "内部エラー: DI がありません".to_string())?;
                    let ty = resolve_column_ref_on_table(
                        &di.decorator_artifacts.table_catalog,
                        sql_table,
                        field,
                    )
                    .ok_or_else(|| format!("列 `{field}` がテーブル `{sql_table}` にありません"))?;
                    if matches!(ty, ValType::ColumnBrand { .. }) {
                        return Ok(("0".to_string(), ty));
                    }
                }
                if let ValType::Struct(struct_name) = obj_ty {
                    return self.emit_struct_field_load(&struct_name, &obj, field);
                }
                if let ValType::ClassInstance(class_name) = obj_ty {
                    return self.emit_class_field_load(&class_name, &obj, field);
                }
                if !matches!(object.as_ref(), Expr::This) {
                    return Err("フィールドアクセスは struct / class 変数または this を想定しています".to_string());
                }
                let (ptr, val_ty) = self.emit_field_ptr(object, field)?;
                Ok((ptr, val_ty))
            }
            Expr::StructLit { type_name, fields } => self.emit_struct_lit(type_name, fields),
            Expr::AnonStructLit { fields } => {
                Err("匿名 struct は単独ではコード生成できません".to_string())
            }
            Expr::New {
                type_name,
                type_args,
                entries,
                struct_fields,
                span: _,
            } => {
                if type_name == "Map" {
                    self.emit_new_map(type_name, type_args, entries)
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
                let scoped_receiver = self.scoped_receiver(receiver)?;
                if scoped_receiver.is_none() && method == "many" {
                    if let Some(r) = self.try_emit_pg_query_many(receiver, args) {
                        return r;
                    }
                }
                if let Expr::Variable { name, .. } = receiver.as_ref() {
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
                    if let Some((recv_ptr, ValType::MapInstance { value_type, .. })) =
                        self.local_allocas.get(name).cloned()
                    {
                        return self.emit_user_map_method(recv_ptr, method, args, &value_type);
                    }
                    if let Some((recv_ptr, ValType::ListInstance { element_type, .. })) =
                        self.local_allocas.get(name).cloned()
                    {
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
                    return Err(format!("未定義の変数です: {name}"));
                }
                if let Expr::Field { object, field } = receiver.as_ref() {
                    let (obj, obj_ty) = self.emit_expr(object)?;
                    if let ValType::Struct(struct_name) = obj_ty {
                        let di = self
                            .di
                            .as_ref()
                            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
                        let (recv, fty) =
                            self.emit_struct_field_load(&struct_name, &obj, field)?;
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
                    _ => return Err(
                        "メソッド呼び出しのレシーバが不正です（this または this.フィールド.method() を想定）"
                            .to_string(),
                    ),
                };
                let di = self
                    .di
                    .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
                let recv_class_decl = di
                    .classes
                    .get(&recv_class)
                    .ok_or_else(|| format!("クラスが見つかりません: {recv_class}"))?;
                let m = recv_class_decl
                    .methods
                    .iter()
                    .find(|m| m.name == *method)
                    .ok_or_else(|| format!("class {recv_class} にメソッド {method} がありません"))?;
                let param_tys = method_param_types(di, m).map_err(|d| d.to_string())?;
                let ret_ty =
                    method_return_type(di, &recv_class, method).map_err(|d| d.to_string())?;
                let mut arg_vals = vec![format!("ptr {recv_ptr}")];
                for (arg, p) in args.iter().zip(&m.params) {
                    let expected = param_tys
                        .get(&p.name)
                        .ok_or_else(|| format!("内部エラー: 仮引数型がありません: {}", p.name))?;
                    let (v, got) = self.emit_expr(arg)?;
                    if !method_arg_assignable(expected, &got) {
                        return Err(format!(
                            "引数 `{}` の型が合いません（codegen）",
                            p.name
                        ));
                    }
                    match expected {
                        ValType::Double => arg_vals.push(format!("double {v}")),
                        ValType::Int => arg_vals.push(format!("i64 {v}")),
                        ValType::Bool => arg_vals.push(format!("i8 {v}")),
                        ValType::Struct(_) => arg_vals.push(format!("ptr {v}")),
                        ValType::String
                        | ValType::Native
                        | ValType::ClassInstance(_)
                        | ValType::MapInstance { .. }
                        | ValType::ListInstance { .. }
                        | ValType::PgConnectionInstance => {
                            arg_vals.push(format!("ptr {v}"))
                        }
                        ValType::Nullable(_) => {
                            return Err("nullable をメソッド引数に渡せません（MVP）".to_string());
                        }
                        ValType::TableHandle { .. }
                        | ValType::ColumnBrand { .. }
                        | ValType::SqlTableParam
                        | ValType::SqlColumnParam
                        | ValType::AnonStruct(_)
                        | ValType::Void => {
                            return Err(format!(
                                "引数 `{}` の型が合いません（codegen）",
                                p.name
                            ));
                        }
                    }
                }
                let ret_llvm = llvm_val_type(&ret_ty);
                if matches!(ret_ty, ValType::Void) {
                    self.emit_line(format!(
                        "  call void @{}({})",
                        method_symbol(&recv_class, method),
                        arg_vals.join(", ")
                    ));
                    return Ok(("0".to_string(), ValType::Void));
                }
                let tmp = self.fresh_tmp();
                self.emit_line(format!(
                    "  {tmp} = call {ret_llvm} @{}({})",
                    method_symbol(&recv_class, method),
                    arg_vals.join(", ")
                ));
                Ok((tmp, ret_ty))
            }
            Expr::Binary { op, left, right } => self.emit_binary(op, left, right),
            Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } => self.emit_ternary(cond, then_expr, else_expr),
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
        self.start_block(then_label.clone());
        let (then_val, val_ty) = self.emit_expr(then_expr)?;
        self.emit_line(format!("  br label %{merge_label}"));
        self.start_block(else_label.clone());
        let (else_val, else_ty) = self.emit_expr(else_expr)?;
        if val_ty != else_ty {
            return Err("三項演算子の両分支の型が一致しません".to_string());
        }
        self.emit_line(format!("  br label %{merge_label}"));
        self.start_block(merge_label.clone());
        let phi = self.fresh_tmp();
        match val_ty {
            ValType::Double => {
                self.emit_line(format!(
                    "  {phi} = phi double [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]"
                ));
            }
            ValType::Int => {
                self.emit_line(format!(
                    "  {phi} = phi i64 [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]"
                ));
            }
            ValType::Bool => {
                self.emit_line(format!(
                    "  {phi} = phi i8 [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]"
                ));
            }
            ValType::String
            | ValType::Native
            | ValType::ClassInstance(_)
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
            ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::SqlTableParam
            | ValType::SqlColumnParam
            | ValType::AnonStruct(_)
            | ValType::Void => {
                return Err("三項演算子に DB コンパイル時専用型は使えません".to_string());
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
        if matches!(op, "==" | "!=") {
            if matches!(right, Expr::Null) {
                if let Some((tag, ty)) = self.emit_nullable_tag_expr(left)? {
                    return self.emit_nullable_null_compare(op, &tag, &ty);
                }
            }
            if matches!(left, Expr::Null) {
                if let Some((tag, ty)) = self.emit_nullable_tag_expr(right)? {
                    return self.emit_nullable_null_compare(op, &tag, &ty);
                }
            }
        }
        let (lhs, lt) = self.emit_expr(left)?;
        let (rhs, rt) = self.emit_expr(right)?;
        if matches!(op, "==" | "!=") {
            if matches!(left, Expr::Null) {
                return self.emit_nullable_null_compare(op, &rhs, &rt);
            }
            if matches!(right, Expr::Null) {
                return self.emit_nullable_null_compare(op, &lhs, &lt);
            }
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
        if lt == ValType::Bool && rt == ValType::Bool {
            if !matches!(op, "==" | "!=") {
                return Err("boolean では == と != のみ使えます".to_string());
            }
            let cmp = self.fresh_tmp();
            let pred = if op == "==" { "eq" } else { "ne" };
            self.emit_line(format!("  {cmp} = icmp {pred} i8 {lhs}, {rhs}"));
            let out = self.fresh_tmp();
            self.emit_line(format!("  {out} = zext i1 {cmp} to i8"));
            return Ok((out, ValType::Bool));
        }
        if lt == ValType::Int && rt == ValType::Int {
            return self.emit_int_binary(op, &lhs, &rhs);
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
        let tmp = self.fresh_tmp();
        self.entry_allocas.push(format!(
            "  {tmp} = alloca {}, align 8",
            type_name(st)
        ));
        let sym = crate::json_ir::decode_symbol_name(st);
        let ok_tmp = self.fresh_tmp();
        self.emit_line(format!(
            "  {ok_tmp} = call i8 @{sym}(ptr {body}, ptr {tmp})"
        ));
        self.last_json_decode_ok = Some(ok_tmp);
        Ok((tmp, ValType::Struct(st.clone())))
    }

    fn emit_json_peek_decode_ok(&mut self) -> Result<(String, ValType), String> {
        let raw = self
            .last_json_decode_ok
            .clone()
            .ok_or_else(|| {
                "Json.peekDecodeOk() は直前の Json.decode の直後にだけ使えます".to_string()
            })?;
        let cmp = self.fresh_tmp();
        self.emit_line(format!("  {cmp} = icmp eq i8 {raw}, 0"));
        let out = self.fresh_tmp();
        self.emit_line(format!("  {out} = zext i1 {cmp} to i8"));
        Ok((out, ValType::Bool))
    }

    fn emit_nullable_tag_expr(
        &mut self,
        expr: &Expr,
    ) -> Result<Option<(String, ValType)>, String> {
        if let Expr::Variable { name, .. } = expr {
            if let Some(fty @ ValType::Nullable(inner)) = self.param_val_types.get(name) {
                let tag = match inner.as_ref() {
                    ValType::String => format!("%{name}"),
                    ValType::Int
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
            ValType::String => {
                self.emit_line(format!("  {tag} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Int | ValType::Double | ValType::Bool => {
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
        let ValType::Nullable(inner) = ty else {
            return Err("null とは nullable 型だけ比較できます".to_string());
        };
        let cmp = self.fresh_tmp();
        let pred = if op == "==" { "eq" } else { "ne" };
        match inner.as_ref() {
            ValType::String => {
                self.emit_line(format!("  {cmp} = icmp {pred} ptr {ptr_v}, null"));
            }
            ValType::Int | ValType::Double | ValType::Bool => {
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

    fn emit_int_binary(
        &mut self,
        op: &str,
        lhs: &str,
        rhs: &str,
    ) -> Result<(String, ValType), String> {
        match op {
            "==" | "!=" | "<" | ">" | "<=" | ">=" => {
                let pred = icmp_predicate(op).ok_or_else(|| format!("未対応の比較です: {op}"))?;
                let cmp = self.fresh_tmp();
                self.emit_line(format!("  {cmp} = icmp {pred} i64 {lhs}, {rhs}"));
                let out = self.fresh_tmp();
                self.emit_line(format!("  {out} = zext i1 {cmp} to i8"));
                Ok((out, ValType::Bool))
            }
            "+" => {
                let tmp = self.fresh_tmp();
                self.emit_line(format!("  {tmp} = add i64 {lhs}, {rhs}"));
                Ok((tmp, ValType::Int))
            }
            "-" => {
                let tmp = self.fresh_tmp();
                self.emit_line(format!("  {tmp} = sub i64 {lhs}, {rhs}"));
                Ok((tmp, ValType::Int))
            }
            "*" => {
                let tmp = self.fresh_tmp();
                self.emit_line(format!("  {tmp} = mul i64 {lhs}, {rhs}"));
                Ok((tmp, ValType::Int))
            }
            "/" => {
                let tmp = self.fresh_tmp();
                self.emit_line(format!("  {tmp} = sdiv i64 {lhs}, {rhs}"));
                Ok((tmp, ValType::Int))
            }
            _ => Err(format!("int では未対応の演算子です: {op}")),
        }
    }

    fn emit_condition_i1(&mut self, cond: &Expr) -> Result<String, String> {
        let (v, ty) = self.emit_expr(cond)?;
        let cmp = self.fresh_tmp();
        match ty {
            ValType::Bool => {
                self.emit_line(format!("  {cmp} = icmp ne i8 {v}, 0"));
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
        Ok(cmp)
    }

    fn emit_assign(&mut self, name: &str, value: &Expr) -> Result<(String, ValType), String> {
        if name == "this" {
            return Err("this への代入はできません".to_string());
        }
        if self.param_names.contains_key(name) && !self.local_allocas.contains_key(name) {
            return Err("引数への代入はできません".to_string());
        }
        let (ptr, ty) = self
            .local_allocas
            .get(name)
            .cloned()
            .ok_or_else(|| {
                format!("代入先の変数がありません（先に let {name} = … で宣言してください）")
            })?;
        let (v, vt) = self.emit_expr(value)?;
        if vt != ty {
            return Err(format!("変数 {name} への代入の型が一致しません"));
        }
        self.store_val(&ptr, ty, &v)?;
        Ok((v, vt))
    }

    fn emit_new_map(
        &mut self,
        type_name: &str,
        type_args: &[String],
        entries: &[(Expr, Expr)],
    ) -> Result<(String, ValType), String> {
        if type_args.len() != 2 {
            return Err("new Map は型引数 2 個が必要です".to_string());
        }
        let key_type = type_args[0].clone();
        let value_type = type_args[1].clone();
        let ptr = self.fresh_tmp();
        self.entry_allocas
            .push(format!("  {ptr} = alloca %Map, align 8"));
        for (key, value) in entries {
            let (k, _) = self.emit_expr(key)?;
            if value_type == "string" {
                let (v, _) = self.emit_expr(value)?;
                self.emit_line(format!(
                    "  call double @naxus_map_set_string(ptr {ptr}, ptr {k}, ptr {v})"
                ));
            } else {
                let vptr = self.emit_map_value_struct(&value_type, value)?;
                self.emit_line(format!(
                    "  call double @naxus_map_set_point(ptr {ptr}, ptr {k}, ptr {vptr})"
                ));
            }
        }
        Ok((
            ptr,
            ValType::MapInstance {
                key_type,
                value_type,
            },
        ))
    }

    fn emit_map_value_struct(
        &mut self,
        struct_name: &str,
        expr: &Expr,
    ) -> Result<String, String> {
        match expr {
            Expr::New {
                type_name,
                struct_fields,
                entries,
                type_args,
                ..
            } if entries.is_empty() && type_args.is_empty() => {
                let (p, _) = self.emit_struct_lit(type_name, struct_fields)?;
                Ok(p)
            }
            Expr::AnonStructLit { fields } => {
                let (p, _) = self.emit_struct_lit(struct_name, fields)?;
                Ok(p)
            }
            other => {
                let (p, ty) = self.emit_expr(other)?;
                if ty != ValType::Struct(struct_name.to_string()) {
                    return Err("Map 初期化の値の型が合いません".to_string());
                }
                Ok(p)
            }
        }
    }

    fn emit_user_map_method(
        &mut self,
        recv_ptr: String,
        method: &str,
        args: &[Expr],
        value_type: &str,
    ) -> Result<(String, ValType), String> {
        let di = self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let map_class = di
            .classes
            .get("Map")
            .ok_or_else(|| "組み込み Map がありません".to_string())?;
        let m = map_class
            .methods
            .iter()
            .find(|m| m.name == method)
            .ok_or_else(|| format!("Map にメソッド {method} がありません"))?;
        let param_tys = method_param_types(di, m).map_err(|d| d.to_string())?;
        let ret_ty = method_return_type(di, "Map", method).map_err(|d| d.to_string())?;
        let mut arg_vals = vec![format!("ptr {recv_ptr}")];
        for (arg, p) in args.iter().zip(&m.params) {
            let expected = param_tys
                .get(&p.name)
                .ok_or_else(|| format!("内部エラー: 仮引数型がありません: {}", p.name))?;
            let (v, got) = self.emit_expr(arg)?;
            if got != *expected {
                return Err(format!(
                    "引数 `{}` の型が合いません（codegen）",
                    p.name
                ));
            }
            match expected {
                ValType::Double => arg_vals.push(format!("double {v}")),
                ValType::Int => arg_vals.push(format!("i64 {v}")),
                ValType::Bool => arg_vals.push(format!("i8 {v}")),
                ValType::Struct(_) => arg_vals.push(format!("ptr {v}")),
                ValType::String | ValType::Native | ValType::ClassInstance(_) => {
                    arg_vals.push(format!("ptr {v}"))
                }
                ValType::MapInstance { .. } | ValType::ListInstance { .. } => {
                    return Err("Map メソッド引数に Map / List は渡せません".to_string())
                }
                ValType::PgConnectionInstance => {
                    return Err("Map メソッド引数に PgConnection は渡せません".to_string())
                }
                ValType::Nullable(_) => {
                    return Err("nullable を Map メソッド引数に渡せません（MVP）".to_string());
                }
                ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::SqlTableParam
            | ValType::SqlColumnParam
            | ValType::AnonStruct(_)
            | ValType::Void => {
                    return Err("Map メソッドに DB コンパイル時専用型は渡せません".to_string());
                }
            }
        }
        let tmp = self.fresh_tmp();
        match method {
            "getInt" if value_type == "int" => {
                let (k, _) = self.emit_expr(&args[0])?;
                self.emit_line(format!(
                    "  {tmp} = call i64 @naxus_map_get_int(ptr {recv_ptr}, ptr {k})"
                ));
                return Ok((tmp, ValType::Int));
            }
            _ => {
                let ret_llvm = llvm_val_type(&ret_ty);
                self.emit_line(format!(
                    "  {tmp} = call {ret_llvm} @{}({})",
                    method_symbol("Map", method),
                    arg_vals.join(", ")
                ));
                return Ok((tmp, ret_ty));
            }
        }
    }

    fn emit_user_list_method(
        &mut self,
        recv_ptr: String,
        method: &str,
        args: &[Expr],
        element_type: &str,
    ) -> Result<(String, ValType), String> {
        let tmp = self.fresh_tmp();
        match (method, element_type) {
            ("length", "string") => {
                self.emit_line(format!(
                    "  {tmp} = call i64 @naxus_list_string_len(ptr {recv_ptr})"
                ));
                Ok((tmp, ValType::Int))
            }
            ("length", "int") => {
                self.emit_line(format!(
                    "  {tmp} = call i64 @naxus_list_int_len(ptr {recv_ptr})"
                ));
                Ok((tmp, ValType::Int))
            }
            ("getString", "string") => {
                if args.len() != 1 {
                    return Err("getString は index 1 引数です".to_string());
                }
                let (idx, _) = self.emit_expr(&args[0])?;
                let raw = self.fresh_tmp();
                self.emit_line(format!(
                    "  {raw} = call ptr @naxus_list_string_get_cstr(ptr {recv_ptr}, i64 {idx})"
                ));
                self.emit_line(format!("  {tmp} = call ptr @naxus_string_from_cstr(ptr {raw})"));
                Ok((tmp, ValType::String))
            }
            ("getInt", "int") => {
                if args.len() != 1 {
                    return Err("getInt は index 1 引数です".to_string());
                }
                let (idx, _) = self.emit_expr(&args[0])?;
                self.emit_line(format!(
                    "  {tmp} = call i64 @naxus_list_int_get(ptr {recv_ptr}, i64 {idx})"
                ));
                Ok((tmp, ValType::Int))
            }
            _ => Err(format!(
                "List<{element_type}> ではメソッド {method} は使えません"
            )),
        }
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
        let param_tys = extern_param_types(di, func).map_err(|d| d.to_string())?;
        let ret_ty = extern_return_type(di, func).map_err(|d| d.to_string())?;
        let mut arg_vals = Vec::new();
        for (arg, p) in args.iter().zip(&func.params) {
            let expected = param_tys
                .get(&p.name)
                .ok_or_else(|| format!("内部エラー: 仮引数型がありません: {}", p.name))?;
            let (v, got) = self.emit_expr(arg)?;
            if !method_arg_assignable(expected, &got) {
                return Err(format!(
                    "引数 `{}` の型が合いません（codegen）",
                    p.name
                ));
            }
            let llvm = llvm_val_type(expected);
            arg_vals.push(format!("{llvm} {v}"));
        }
        let ret_llvm = llvm_val_type(&ret_ty);
        if matches!(ret_ty, ValType::Void) {
            self.emit_line(format!(
                "  call void @{callee}({})",
                arg_vals.join(", ")
            ));
            return Ok(("0".to_string(), ValType::Void));
        }
        let tmp = self.fresh_tmp();
        self.emit_line(format!(
            "  {tmp} = call {ret_llvm} @{callee}({})",
            arg_vals.join(", ")
        ));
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
            s.push_str(
                "  call double @naxus_map_get_point_into(ptr %this, ptr %key, ptr %dest)\n",
            );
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
    match ty {
        "double" => ValType::Double,
        "native" => ValType::Native,
        _ => ValType::ClassInstance(ty.to_string()),
    }
}

fn llvm_val_type(ty: &ValType) -> &'static str {
    match ty {
        ValType::Double => "double",
        ValType::Int => "i64",
        ValType::Bool => "i8",
        ValType::String
        | ValType::Native
        | ValType::ClassInstance(_)
        | ValType::MapInstance { .. }
        | ValType::ListInstance { .. }
        | ValType::PgConnectionInstance => "ptr",
        ValType::Struct(_) => "ptr",
        ValType::Nullable(inner) if matches!(inner.as_ref(), ValType::String) => "ptr",
        ValType::Nullable(_) => "i8",
        ValType::TableHandle { .. }
            | ValType::ColumnBrand { .. }
            | ValType::SqlTableParam
            | ValType::SqlColumnParam
            | ValType::AnonStruct(_) => "ptr",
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

fn emit_string_literals(out: &mut String, literals: &[String]) {
    for (i, lit) in literals.iter().enumerate() {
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