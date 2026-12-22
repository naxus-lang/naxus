use super::super::*;

impl FunctionEmitter<'_> {
    pub(crate) fn emit_console_log(&mut self, args: &[Expr]) -> Result<(String, ValType), String> {
        debug_assert!(!args.is_empty(), "check should reject empty console.log");
        for arg in args {
            let (val, ty) = self.emit_expr(arg)?;
            match ty {
                ValType::Double => {
                    self.emit_line(format!("  call void @naxus_console_log(double {val})"));
                }
                ValType::Number(n) => self.log_numeric(n, &val),
                ValType::Int => {
                    self.emit_line(format!("  call void @naxus_console_log_int(i64 {val})"));
                }
                ValType::String | ValType::Decimal => {
                    self.emit_line(format!("  call void @naxus_console_log_string(ptr {val})"));
                }
                _ => {
                    return Err(
                        "console.log の引数は double / int / string のみです（codegen）"
                            .to_string(),
                    );
                }
            }
        }
        let zero = self.fresh_tmp();
        self.emit_line(format!("  {zero} = fadd double 0.0, 0.0"));
        Ok((zero, ValType::Double))
    }
}
