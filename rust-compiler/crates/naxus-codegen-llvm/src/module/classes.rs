use super::super::*;

pub(crate) fn emit_class_methods(
    modules: &mut [units::Unit],
    di: &ResolvedDi,
    partition: Partition,
    checked: &CheckedProgram,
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
                out.push_str(&emit_class_method(
                    di,
                    class,
                    &handle,
                    string_literals,
                    None,
                )?);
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
            out.push_str(&emit_class_method(
                di,
                map_class,
                method,
                string_literals,
                None,
            )?);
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
        let code = emit_method_mode(
            di,
            class,
            method,
            &mut unit.literals,
            dispatch,
            Some(checked),
        )?;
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
            type_symbol(&class.name)
        ));
        s.push_str(&format!("  store {zero}, ptr %field.{i}, align 8\n"));
    }
    for (i, p) in class.ctor_params.iter().enumerate() {
        let slot = base + i;
        s.push_str(&format!(
            "  %field.{slot} = getelementptr {}, ptr %this, i32 0, i32 {slot}\n",
            type_symbol(&class.name)
        ));
        s.push_str(&format!(
            "  store ptr %{}, ptr %field.{slot}, align 8\n",
            p.name
        ));
    }
    s.push_str("  ret void\n}\n");
    Ok(s)
}

pub(crate) fn emit_class_method(
    di: &ResolvedDi,
    class: &ClassDecl,
    method: &naxus_syntax::ast::MethodDecl,
    string_literals: &mut Vec<String>,
    checked: Option<&CheckedProgram>,
) -> Result<String, String> {
    emit_method_mode(di, class, method, string_literals, false, checked)
}

fn emit_method_mode(
    di: &ResolvedDi,
    class: &ClassDecl,
    method: &naxus_syntax::ast::MethodDecl,
    string_literals: &mut Vec<String>,
    dispatch: bool,
    checked: Option<&CheckedProgram>,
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
    let mut emit = FunctionEmitter::new_method(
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
    emit.calls = checked.map(CheckedProgram::calls);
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
        if emit.transaction.enabled {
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
        let mut wrapper = FunctionEmitter::new_method(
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
