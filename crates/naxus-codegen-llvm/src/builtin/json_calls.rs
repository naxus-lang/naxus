use super::super::*;

impl FunctionEmitter<'_> {
    pub(crate) fn emit_json_encode(&mut self, arg: &Expr) -> Result<(String, ValType), String> {
        let (value, ty) = self.emit_expr(arg)?;
        let (name, list) = match ty {
            ValType::Struct(n) => (n, 0),
            ValType::ListInstance { element_type, .. } => (element_type, 1),
            _ => return Err("Json.encode には struct または List<struct> が必要です".into()),
        };
        let fields = &self.di.unwrap().structs[&name].fields;
        let count = fields.len();
        let schema = self.fresh_tmp();
        self.body.alloca(format!(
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

    pub(crate) fn emit_json_decode(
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
            let sym = builtin::json::json_list_decode_symbol_name(&element);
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
        let sym = builtin::json::decode_symbol_name(st);
        let ok_tmp = self.fresh_tmp();
        self.emit_line(format!(
            "  {ok_tmp} = call i8 @{sym}(ptr {body}, ptr {tmp})"
        ));
        self.last_json_decode_ok = Some(ok_tmp);
        Ok((tmp, ValType::Struct(st.clone())))
    }

    pub(crate) fn emit_json_peek_decode_ok(&mut self) -> Result<(String, ValType), String> {
        let raw = self.last_json_decode_ok.clone().ok_or_else(|| {
            "Json.peekDecodeOk() は直前の Json.decode の直後にだけ使えます".to_string()
        })?;
        let cmp = self.fresh_tmp();
        self.emit_line(format!("  {cmp} = icmp eq i8 {raw}, 0"));
        let out = self.fresh_tmp();
        self.emit_line(format!("  {out} = zext i1 {cmp} to i8"));
        Ok((out, ValType::Bool))
    }
}
