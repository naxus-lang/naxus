use super::super::*;

impl FunctionEmitter<'_> {
    pub(crate) fn emit_http_parse_query(
        &mut self,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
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

    pub(crate) fn emit_http_get(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        if args.len() != 1 {
            return Err("Http.get は 1 引数です".to_string());
        }
        let (url, _) = self.emit_expr(&args[0])?;
        let tmp = self.fresh_tmp();
        self.emit_line(format!("  {tmp} = call ptr @naxus_http_get(ptr {url})"));
        Ok((tmp, ValType::String))
    }

    pub(crate) fn emit_http_serve(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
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
        let (inst_ptr, handle_sym) = if self.di.is_some_and(entry::enabled) {
            let ctx = self.fresh_tmp();
            let app_slot = self.fresh_tmp();
            let app = self.fresh_tmp();
            let handler_slot = self.fresh_tmp();
            self.body
                .alloca(format!("  {ctx} = alloca ptr, i32 2, align 8"));
            self.emit_line(format!(
                "  {app_slot} = getelementptr %Naxus.State, ptr %nx.state, i32 0, i32 1"
            ));
            self.emit_line(format!("  {app} = load ptr, ptr {app_slot}"));
            self.emit_line(format!("  store ptr {app}, ptr {ctx}"));
            self.emit_line(format!(
                "  {handler_slot} = getelementptr ptr, ptr {ctx}, i32 1"
            ));
            self.emit_line(format!("  store ptr {inst_ptr}, ptr {handler_slot}"));
            (ctx, format!("nx.http.{handler_class}"))
        } else {
            (inst_ptr, method_symbol(&handler_class, "handle"))
        };
        let tmp = self.fresh_tmp();
        let serve = if self
            .di
            .is_some_and(|di| di.decorator_artifacts.server.as_ref() == Some(&handler_class))
        {
            "nx_web_serve"
        } else {
            "naxus_http_serve"
        };
        self.emit_line(format!(
            "  {tmp} = call double @{serve}(double {port}, ptr {inst_ptr}, ptr @{handle_sym})"
        ));
        Ok((tmp, ValType::Double))
    }
}
