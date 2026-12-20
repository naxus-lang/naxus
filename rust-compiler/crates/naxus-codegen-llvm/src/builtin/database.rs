use super::super::*;

impl FunctionEmitter<'_> {
    pub(crate) fn try_emit_const_query(
        &mut self,
        call: &Expr,
    ) -> Option<Result<(String, ValType), String>> {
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
        let sym = builtin::json::json_list_decode_symbol_name(&plan.row_struct);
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

    pub(crate) fn emit_pg_connection_open(
        &mut self,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        let slot = self.fresh_tmp();
        self.body
            .alloca(format!("  {slot} = alloca %LegacyPg, align 8"));
        self.emit_line(format!("  call void @LegacyPg_init(ptr {slot})"));
        self.own_temp(&slot, &ValType::PgConnectionInstance);
        self.emit_instance_call(slot.clone(), "LegacyPg".into(), "connect", args)?;
        Ok((slot, ValType::PgConnectionInstance))
    }

    pub(crate) fn emit_user_pg_connection_method(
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

    pub(crate) fn emit_kv_set(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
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

    pub(crate) fn emit_kv_get(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        if args.len() != 1 {
            return Err("Kv.get は 1 引数です".to_string());
        }
        let (k, _) = self.emit_expr(&args[0])?;
        let tmp = self.fresh_tmp();
        self.emit_line(format!("  {tmp} = call ptr @naxus_kv_get(ptr {k})"));
        Ok((self.owned_string(&tmp), ValType::String))
    }

    pub(crate) fn emit_kv_del(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        if args.len() != 1 {
            return Err("Kv.del は 1 引数です".to_string());
        }
        let (k, _) = self.emit_expr(&args[0])?;
        let tmp = self.fresh_tmp();
        self.emit_line(format!("  {tmp} = call double @naxus_kv_del(ptr {k})"));
        Ok((tmp, ValType::Double))
    }

    pub(crate) fn emit_pg_handle(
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
}
