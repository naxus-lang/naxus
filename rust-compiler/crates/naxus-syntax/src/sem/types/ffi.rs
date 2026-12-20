use super::{
    Diagnostic, Expr, HashMap, MethodTypes, ResolvedDi, ValType, err, format_val_type, infer_expr,
    infer_receiver, method_arg_assignable, primitive_name_to_val, split_angle_type,
};

pub fn extern_return_type(
    di: &ResolvedDi,
    func: &crate::ast::FunctionAst,
) -> Result<ValType, Diagnostic> {
    if func.c_abi {
        return crate::sem::ffi::result(di, func);
    }
    if let Some((base, args)) = split_angle_type(&func.return_type_name) {
        if base == "Array" && matches!(args.as_slice(),[item,_] if item=="u8") {
            return crate::sem::array::sequence_type(&base, &args);
        }
    }
    resolve_ffi_type(di, &func.return_type_name)
}

pub fn extern_param_types(
    di: &ResolvedDi,
    func: &crate::ast::FunctionAst,
) -> Result<HashMap<String, ValType>, Diagnostic> {
    let mut m = HashMap::new();
    for p in &func.params {
        let ty = if func.c_abi {
            crate::sem::ffi::parameter(di, &p.type_name)?
        } else if p.type_name == "Slice<u8>" {
            crate::sem::array::sequence_type("Slice", &["u8".into()])?
        } else {
            resolve_ffi_type(di, &p.type_name)?
        };
        if p.is_variadic || ty == ValType::Void || m.insert(p.name.clone(), ty).is_some() {
            return Err(Diagnostic::new(format!(
                "extern の仮引数が不正です: {}",
                p.name
            )));
        }
    }
    Ok(m)
}

pub(in crate::sem) fn native_handle(
    di: &ResolvedDi,
    args: &[String],
) -> Result<ValType, Diagnostic> {
    if let [tag] = args {
        if di.native_releases.contains_key(tag) {
            return Ok(ValType::NativeHandle(tag.clone()));
        }
    }
    Err(Diagnostic::new(
        "NativeHandle<T> の T には extern type を 1 個指定してください",
    ))
}

fn resolve_ffi_type(di: &ResolvedDi, type_name: &str) -> Result<ValType, Diagnostic> {
    // The Naxus runtime ABI passes integer lists by borrow and returns
    // freshly owned lists, as in Task.readBytesAsync. C ABI rules are separate.
    if type_name == "List<int>" {
        return Ok(ValType::ListInstance {
            element_type: "int".into(),
            anon_element: None,
        });
    }
    if let Some((base, args)) = split_angle_type(type_name) {
        if base == "NativeHandle" {
            return native_handle(di, &args);
        }
    }
    if let Some(v) = primitive_name_to_val(type_name) {
        return Ok(v);
    }
    if di.structs.contains_key(type_name) {
        return Err(Diagnostic::new(
            "struct は @Repr と extern \"C\" で明示してください",
        ));
    }
    Err(Diagnostic::new(format!(
        "extern の未知の型です: {type_name}"
    )))
}

pub(super) fn infer_extern_call(
    ctx: &mut MethodTypes<'_>,
    callee: &str,
    args: &[Expr],
    where_at: &str,
) -> Result<ValType, Diagnostic> {
    if let Some(t) = crate::sem::ffi::builtin(ctx, callee, args, where_at)? {
        return Ok(t);
    }
    let func = ctx.di.extern_fns.get(callee).ok_or_else(|| {
        err(
            where_at,
            format!("未定義の関数です: {callee}（extern で宣言し import してください）"),
        )
    })?;
    if !func.is_extern {
        return Err(err(
            where_at,
            format!("内部エラー: {callee} は extern ではありません"),
        ));
    }
    if args.len() != func.params.len() {
        return Err(err(
            where_at,
            format!(
                "引数の個数が合いません: {callee} は {} 個（いま: {}）",
                func.params.len(),
                args.len()
            ),
        ));
    }
    let param_tys = extern_param_types(ctx.di, func)?;
    for (arg, p) in args.iter().zip(&func.params) {
        let expected = param_tys
            .get(&p.name)
            .cloned()
            .ok_or_else(|| Diagnostic::new("内部エラー: 仮引数型がありません".to_string()))?;
        if let ValType::NativeHandle(tag) = &expected
            && ctx.di.native_releases[tag] == callee
        {
            return Err(err(
                where_at,
                format!("解放関数 {callee} は直接呼び出せません"),
            ));
        }
        if matches!(expected, ValType::NativeHandle(_)) && matches!(arg, Expr::Call { .. }) {
            return Err(err(
                where_at,
                "NativeHandle は所有者に束縛してから使用してください",
            ));
        }
        if func.c_abi && crate::sem::ffi::argument(ctx, arg, &expected, where_at)? {
            continue;
        }
        let at = if matches!(expected, ValType::NativeHandle(_))
            && matches!(arg, Expr::Field { object, .. } if matches!(object.as_ref(), Expr::This))
        {
            infer_receiver(ctx, arg, where_at)?
        } else {
            infer_expr(ctx, arg, where_at)?
        };
        if !method_arg_assignable(&expected, &at) {
            return Err(err(
                where_at,
                format!(
                    "引数 `{}` の型が合いません（期待 {}、いま {}）",
                    p.name,
                    format_val_type(&expected),
                    format_val_type(&at)
                ),
            ));
        }
    }
    extern_return_type(ctx.di, func)
}
