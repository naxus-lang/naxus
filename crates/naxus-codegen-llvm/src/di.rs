use super::*;

pub(super) fn emit_bootstrap_main_arena(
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

pub(super) fn emit_bootstrap_main_stack(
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
            type_symbol(class_name)
        ));
        instances.insert(class_name.clone(), inst);
    }

    emit_inits_and_run(&mut s, &order, di, &instances, mode)?;
    s.push_str(mode.epilogue());
    out.push_str(&s);
    Ok(())
}

pub(super) fn emit_inits_and_run(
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

pub(super) fn emit_lifecycle_method_call(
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

pub(super) fn init_call(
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

pub(super) fn emit_lli_exit_wrapper(argv: bool) -> String {
    let entry = if argv {
        "declare void @nx_process_init(i32, ptr)\ndefine i32 @main(i32 %argc, ptr %argv) {\nentry:\n  call void @nx_process_init(i32 %argc, ptr %argv)"
    } else {
        "define i32 @main() {\nentry:"
    };
    format!(
        "\n; lli 実行用\n{entry}\n  %naxus_ret = call double @__naxus_user_main()\n  %exit = fptosi double %naxus_ret to i32\n  ret i32 %exit\n}}\n"
    )
}
