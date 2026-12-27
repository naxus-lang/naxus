use super::*;

fn handle_names(f: &FunctionAst) -> impl Iterator<Item = String> + '_ {
    f.params
        .iter()
        .map(|p| &p.type_name)
        .chain([&f.return_type_name])
        .filter_map(|ty| {
            let (base, mut args) = split_angle_type(ty.trim_end_matches('?'))?;
            if base == "NativeHandle" && args.len() == 1 {
                args.pop()
            } else {
                None
            }
        })
}

impl ImportGraph {
    pub(super) fn visit(
        &mut self,
        loader: &mut dyn SourceLoader,
        path: &Path,
    ) -> Result<(), LoadError> {
        // The entry and explicit imports are canonical. Directory imports enumerate
        // regular files directly under a canonical directory (no symlinks).
        let canonical = path.to_owned();

        if self.loaded_files.contains(&canonical) {
            return Ok(());
        }

        if !self.visiting.insert(canonical.clone()) {
            return Err(format!(
                "{}: import に循環があります（同じ .nx を import 経路で二度たどっています）",
                path.display()
            )
            .into());
        }

        let mut unit = loader.load_source_detailed(&canonical)?;
        let mut imports = HashSet::new();
        match &unit.decl {
            FileDecl::Class(class) => {
                if class.decorators.iter().any(|d| d.name == "#Mock") {
                    return Err(format!("{}: @Mock() はテスト専用です", path.display()).into());
                }
                if loader.test_entry() != Some(canonical.as_path()) {
                    validate_type_name_for_file(&canonical, &class.name)?;
                }
                if self.classes.contains_key(&class.name) {
                    return Err(format!("クラス名が重複しています: {}", class.name).into());
                }
                if self.structs.contains_key(&class.name) {
                    return Err(
                        format!("型名が class と struct で重複しています: {}", class.name).into(),
                    );
                }
                for (member, init) in &unit.constants {
                    if class.methods.iter().any(|m| m.name == *member) {
                        return Err(format!("{}.{member} が重複しています", class.name).into());
                    }
                    self.module_exports.push(ModuleExport {
                        name: format!("{}.{member}", class.name),
                        init: init.clone(),
                        source: canonical.clone(),
                    });
                }
                let class_name = class.name.clone();
                let mut loaded = class.clone();
                loaded.source = Some(canonical.clone());
                self.classes.insert(class_name.clone(), loaded);
                self.class_files.insert(class_name, canonical.clone());
            }
            FileDecl::Struct(st) | FileDecl::Enum(st) => {
                validate_type_name_for_file(&canonical, &st.name)?;
                if self.structs.contains_key(&st.name) {
                    return Err(format!("struct 名が重複しています: {}", st.name).into());
                }
                if self.classes.contains_key(&st.name) {
                    return Err(
                        format!("型名が class と struct で重複しています: {}", st.name).into(),
                    );
                }
                let struct_name = st.name.clone();
                self.structs.insert(struct_name.clone(), st.clone());
                self.struct_files.insert(struct_name, canonical.clone());
            }
            FileDecl::Extern {
                resources: tags,
                functions: fns,
                transfers,
            } => {
                if !transfers.is_empty() {
                    // Skip only the handles used exclusively by unsupported transfers.
                    // An ordinary C declaration using the same type still needs it.
                    let mut only: HashSet<_> = transfers
                        .iter()
                        .flat_map(|(f, _)| handle_names(f))
                        .collect();
                    for name in fns.iter().flat_map(handle_names) {
                        only.remove(&name);
                    }
                    for (_, attr) in tags {
                        only.remove(attr.name.as_str());
                    }
                    unit.imports.retain_mut(|import| {
                        if import.names.is_empty() {
                            return true;
                        }
                        import.names.retain(|name| !only.contains(name.as_str()));
                        !import.names.is_empty()
                    });
                    for (f, _) in transfers {
                        if self
                            .ffi
                            .files
                            .insert(f.name.clone(), canonical.clone())
                            .is_some()
                        {
                            return Err(format!("extern 関数名が重複しています: {}", f.name).into());
                        }
                        self.ffi.transfers.insert(f.name.clone());
                    }
                }
                if !is_ffi_file(&canonical) {
                    return Err(format!(
                        "{}: extern 専用ファイル名は `*-self.ffi.nx` にしてください",
                        path.display()
                    )
                    .into());
                }
                for (tag, dec) in tags {
                    if self
                        .ffi
                        .files
                        .insert(tag.clone(), canonical.clone())
                        .is_some()
                    {
                        return Err(format!("extern type が重複しています: {tag}").into());
                    }
                    let [crate::ast::Expr::String(release)] = dec.args.as_slice() else {
                        return Err(format!(
                            "extern type {tag}: 解放関数名を文字列で指定してください"
                        )
                        .into());
                    };
                    let handle = format!("NativeHandle<{tag}>");
                    if !fns.iter().any(|f| {
                    f.name == *release && f.return_type_name == "void"
                        && matches!(f.params.as_slice(), [p] if !p.is_variadic && p.type_name == handle)
                }) {
                    return Err(format!("{}: 解放関数 {release}(handle: {handle}): void が必要です", path.display()).into());
                }
                    self.ffi.resources.insert(tag.clone(), dec.clone());
                }
                for f in fns {
                    if self
                        .ffi
                        .files
                        .insert(f.name.clone(), canonical.clone())
                        .is_some()
                    {
                        return Err(format!("extern 関数名が重複しています: {}", f.name).into());
                    }
                    self.ffi.functions.insert(f.name.clone(), f.clone());
                }
            }
        }

        let mut edges = Vec::new();
        let declarations = expand_official(unit.imports);
        let mut prepared = loader
            .prepare_imports(&canonical, &declarations)
            .into_iter();
        for import in declarations {
            let directory = import.names.is_empty();
            let files = prepared
                .next()
                .unwrap_or_else(|| import_files(&canonical, &import.path, directory))
                .map_err(|e| import_error(&canonical, &import.path, e))?;
            loader.imported(&canonical, &import.path, directory, &files);
            for resolved in files {
                let names = if !directory {
                    import.names.clone()
                } else if is_ffi_file(&resolved) {
                    vec![]
                } else {
                    vec![expected_type_from_path(&resolved)?]
                };
                self.visit(loader, &resolved)?;
                for name in &names {
                    if imports.insert(name.clone()) {
                        edges.push(name.clone());
                    }
                    if is_ffi_file(&resolved) {
                        if self.ffi.transfers.contains(name)
                            && self.ffi.files.get(name) == Some(&resolved)
                        {
                            return Err(format!(
                                "{}: {name} の所有権移転には Naxus 製コンパイラが必要です",
                                path.display()
                            )
                            .into());
                        }
                        if self.ffi.files.get(name) != Some(&resolved) {
                            return Err(format!(
                                "{}: import {{ {name} }} は {} に extern 宣言がありません",
                                path.display(),
                                resolved.display()
                            )
                            .into());
                        }
                    } else {
                        let expected = expected_type_from_path(&resolved)?;
                        if name != &expected {
                            return Err(format!(
                                "{}: import {{ {name} }} は {expected} にしてください",
                                path.display()
                            )
                            .into());
                        }
                    }
                }
            }
        }
        let require_import = |name: &str| {
            if imports.contains(name) {
                Ok(())
            } else {
                Err(format!("{}: {name} を import してください", path.display()))
            }
        };
        if let FileDecl::Extern {
            resources: tags,
            functions,
            ..
        } = &unit.decl
        {
            for (_, dec) in tags {
                require_import(&dec.name)?;
            }
            for tag in functions.iter().flat_map(handle_names) {
                if !tags.iter().any(|(t, _)| t == &tag) {
                    require_import(&tag)?;
                }
            }
        }
        if let FileDecl::Class(c) = &unit.decl {
            for field in &c.instance_fields {
                if let Some((base, args)) = split_angle_type(field.type_name.trim_end_matches('?'))
                    && base == "NativeHandle"
                {
                    if !c.type_params.is_empty()
                        || !matches!(
                            (c.kind.clone(), field.type_name.ends_with('?')),
                            (DeclKind::Object, false) | (DeclKind::Class, true)
                        )
                    {
                        return Err(format!(
                        "{}: NativeHandle は object、nullable は Lifecycle class の private フィールド専用です",
                        path.display()
                    ).into());
                    }
                    if let [tag] = args.as_slice() {
                        require_import(tag)?;
                    }
                }
            }
            self.direct_imports.insert(c.name.clone(), edges);
            let class = self.classes.get_mut(&c.name).unwrap();
            let mut visible = HashSet::new();
            for exp in self.module_exports.iter() {
                if exp
                    .name
                    .split_once('.')
                    .is_some_and(|(ns, _)| imports.contains(ns) || ns == c.name)
                {
                    visible.insert(exp.name.clone());
                    self.imported_module_bindings.insert(exp.name.clone());
                }
            }
            for (_, init) in &unit.constants {
                crate::program::constants::check_initializer(init, &imports, &c.name)
                    .map_err(|e| format!("{}: {e}", canonical.display()))?;
            }
            let enum_names = imports
                .iter()
                .filter(|n| self.structs.get(*n).is_some_and(StructDecl::is_enum))
                .cloned()
                .collect();
            crate::program::constants::bind_names(class, &visible, &enum_names)
                .map_err(|e| format!("{}: {e}", canonical.display()))?;
        }
        self.loaded_files.insert(canonical.clone());
        self.visiting.remove(&canonical);
        Ok(())
    }
}
