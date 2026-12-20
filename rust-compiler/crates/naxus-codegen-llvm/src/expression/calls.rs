use super::super::*;

impl FunctionEmitter<'_> {
    pub(crate) fn try_emit_generic_factory(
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

    pub(crate) fn emit_new_map(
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

    pub(crate) fn emit_user_map_method(
        &mut self,
        recv_ptr: String,
        method: &str,
        args: &[Expr],
        value_type: &str,
    ) -> Result<(String, ValType), String> {
        collection::emit_map_method(self, &recv_ptr, method, args, value_type)
    }

    pub(crate) fn emit_user_list_method(
        &mut self,
        recv_ptr: String,
        method: &str,
        args: &[Expr],
        element_type: &str,
    ) -> Result<(String, ValType), String> {
        collection::emit_list_method(self, &recv_ptr, method, args, element_type)
    }

    pub(crate) fn emit_extern_call(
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
