use super::*;

fn validate_struct_field_type(
    st: &StructDecl,
    field: &StructField,
    di: &ResolvedDi,
) -> Result<(), Diagnostic> {
    validate_spread(st, field)?;
    if field.type_name == "_" {
        return Ok(());
    }
    if st.type_params.contains(&field.type_name) {
        if !field.type_args.is_empty() {
            return Err(Diagnostic::new("型パラメータに型引数は付けられません"));
        }
        return Ok(());
    }
    if matches!(
        field.type_name.as_str(),
        LIST_BUILTIN | MAP_BUILTIN | "Array" | "Slice"
    ) {
        if field.type_name == "Array"
            && !field.nullable
            && matches!(field.type_args.as_slice(), [arg,_] if st.type_params.contains(arg))
        {
            return Ok(());
        }
        let item = match (field.type_name.as_str(), field.type_args.as_slice()) {
            (LIST_BUILTIN, [item]) => Some(item),
            (MAP_BUILTIN, [key, item]) if key == "string" => Some(item),
            _ => None,
        };
        if let Some(item) = item {
            if st.type_params.contains(item) {
                return Ok(());
            }
            if let Some((base, args)) = split_angle_type(item) {
                return validate_struct_application(st, &base, &args, di);
            }
        }
        return struct_field_decl_type(field, di).map(|_| ());
    }
    let template = di.structs.get(&field.type_name);
    if field.type_args.is_empty() && template.is_none_or(|s| s.type_params.is_empty()) {
        return struct_field_decl_type(field, di).map(|_| ());
    }
    validate_struct_application(st, &field.type_name, &field.type_args, di)
}

fn validate_struct_application(
    st: &StructDecl,
    name: &str,
    args: &[String],
    di: &ResolvedDi,
) -> Result<(), Diagnostic> {
    if name == "Array" {
        let mut args = args.to_vec();
        if let Some(item) = args.first_mut()
            && st.type_params.contains(item)
        {
            *item = "u8".into();
        }
        return crate::sem::array::sequence_type(name, &args).map(|_| ());
    }
    let template = di
        .structs
        .get(name)
        .ok_or_else(|| Diagnostic::new(format!("struct `{name}` が見つかりません")))?;
    check_arity(template, args)?;
    for arg in args {
        if arg == "_" || st.type_params.contains(arg) || is_primitive_type(arg) {
            continue;
        }
        if let Some((inner, nested)) = split_angle_type(arg) {
            validate_struct_application(st, &inner, &nested, di)?;
        } else if di
            .structs
            .get(arg)
            .is_none_or(|s| !s.type_params.is_empty())
        {
            return Err(Diagnostic::new(format!("未知の型引数です: `{arg}`")));
        }
    }
    Ok(())
}

pub(super) fn validate_all_struct_fields(
    structs: &mut HashMap<String, StructDecl>,
    struct_files: &HashMap<String, PathBuf>,
) -> Result<(), String> {
    let di = ResolvedDi {
        parallel: vec![],
        layouts: Default::default(),
        native_releases: Default::default(),
        ownership: Default::default(),
        classes: HashMap::new(),
        views: Default::default(),
        structs: structs
            .clone()
            .into_iter()
            .filter(|(_, s)| !s.is_view)
            .collect(),
        extern_fns: HashMap::new(),
        providers: vec![],
        scope_providers: Default::default(),
        entry_class: ENTRY_CLASS.to_string(),
        entry_method: "run".to_string(),
        decorator_artifacts: DecoratorArtifacts::default(),
        module_globals: HashMap::new(),
        imported_globals: HashMap::new(),
        warnings: vec![],
    };
    let mut instances = HashMap::new();
    for (name, st) in structs.iter_mut() {
        let path = struct_files
            .get(name)
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| name.clone());
        if st.is_enum()
            && (is_primitive_type(name)
                || matches!(
                    name.as_str(),
                    "List"
                        | "Map"
                        | "Array"
                        | "Slice"
                        | "Error"
                        | "void"
                        | "native"
                        | "RoundingMode"
                ))
        {
            return Err(format!("{path}: enum に予約済みの型名 {name} は使えません"));
        }
        let mut seen = HashSet::new();
        for variant in &mut st.variants {
            let at = format!("{path}:{}:{}", variant.span.line, variant.span.column);
            if !seen.insert(&variant.name) {
                return Err(format!("{at}: {name}.{} が重複しています", variant.name));
            }
            if let Some(ty) = &mut variant.payload {
                let actual = crate::sem::generics::concrete_type(
                    &mut instances,
                    &di.structs,
                    ty,
                    &mut HashSet::new(),
                )
                .map_err(|d| format!("{at}: {}", d.message))?;
                if !is_primitive_type(&actual)
                    && !di
                        .structs
                        .get(&actual)
                        .or_else(|| instances.get(&actual))
                        .is_some_and(|d| !d.is_enum())
                {
                    return Err(format!(
                        "{at}: enum の値には基本型または具体的な struct が必要です"
                    ));
                }
                *ty = actual;
            }
        }
        for param in &st.type_params {
            if is_primitive_type(param) || matches!(param.as_str(), LIST_BUILTIN | MAP_BUILTIN) {
                return Err(format!(
                    "{path}: struct {name} の型パラメータに組み込み型 `{param}` は使えません"
                ));
            }
        }
        if st.is_view
            && (!st.type_params.is_empty() || !st.decorators.is_empty() || st.fields.is_empty())
        {
            return Err(format!(
                "{path}: view にはフィールドが必要です。型引数・デコレータは使えません"
            ));
        }
        let mut fields = HashSet::new();
        for field in &mut st.fields {
            if !fields.insert(&field.name) {
                return Err(format!(
                    "{path}: struct {name} のフィールド `{}` が重複しています",
                    field.name
                ));
            }
            let diagnostic = |d: Diagnostic| {
                format!(
                    "{path}: struct {name} のフィールド `{}`: {}",
                    field.name, d.message
                )
            };
            if st.is_view {
                crate::sem::types::view_field_type(&di, field).map_err(diagnostic)?;
                continue;
            }
            validate_struct_field_type(&di.structs[name], field, &di).map_err(diagnostic)?;
            if st.type_params.is_empty()
                && matches!(field.type_name.as_str(), LIST_BUILTIN | MAP_BUILTIN)
                && let Some(item) = field.type_args.last_mut()
                && let Some((base, args)) = split_angle_type(item)
            {
                let Some(decl) = di.structs.get(&base) else {
                    return Err(diagnostic(Diagnostic::new(
                        "コレクションの要素には具体的な struct を指定してください",
                    )));
                };
                *item = ensure_monomorph_in_map(&mut instances, &di.structs, decl, &args)
                    .map_err(diagnostic)?;
            }
            // 非ジェネリック struct の Box<int> などは `new` を待たず具体化する。
            if st.type_params.is_empty()
                && !field.type_args.is_empty()
                && !matches!(
                    field.type_name.as_str(),
                    LIST_BUILTIN | MAP_BUILTIN | "Array" | "Slice"
                )
            {
                field.type_name = ensure_monomorph_in_map(
                    &mut instances,
                    &di.structs,
                    &di.structs[&field.type_name],
                    &field.type_args,
                )
                .map_err(diagnostic)?;
                field.type_args.clear();
            }
        }
    }
    structs.extend(instances);
    let mut checked = HashSet::new();
    let mut active = HashSet::new();
    for st in structs.values() {
        check_struct_cycles(st, structs, &mut active, &mut checked)?;
    }
    Ok(())
}

// struct は値として埋め込まれるため、単態化後も含めサイズが有限である必要がある。
fn check_struct_cycles<'a>(
    st: &'a StructDecl,
    structs: &'a HashMap<String, StructDecl>,
    active: &mut HashSet<&'a str>,
    checked: &mut HashSet<&'a str>,
) -> Result<(), String> {
    if checked.contains(st.name.as_str()) {
        return Ok(());
    }
    if !active.insert(&st.name) {
        return Err(format!("struct `{}` のフィールドに循環があります", st.name));
    }
    for v in &st.variants {
        if let Some(inner) = v.payload.as_ref().and_then(|t| structs.get(t)) {
            check_struct_cycles(inner, structs, active, checked)?;
        }
    }
    for field in &st.fields {
        if !st.type_params.contains(&field.type_name) {
            if let Some(nested) = structs.get(&field.type_name) {
                check_struct_cycles(nested, structs, active, checked)?;
            }
        }
    }
    active.remove(st.name.as_str());
    checked.insert(&st.name);
    Ok(())
}
