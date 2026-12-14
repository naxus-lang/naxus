//! Decimal temporaries follow the owned string ABI. Only successful results
//! become owned; the failure edge runs the same cleanup as a source throw.
use super::{Expr, FnEmit, Numeric, ValType, icmp_predicate, intern_string_literal};

pub(super) fn declarations(out: &mut String) {
    out.push_str("declare ptr @naxus_decimal_parse(ptr)\ndeclare ptr @naxus_decimal_from_int(i64, i32)\ndeclare i32 @naxus_decimal_cmp(ptr, ptr)\ndeclare ptr @naxus_decimal_calc(i32, ptr, ptr, i64, i32, ptr)\n");
}

impl FnEmit<'_> {
    pub(super) fn decimal_const(&mut self, raw: &str) -> String {
        format!(
            "@naxus.str.{}",
            intern_string_literal(self.string_literals, raw)
        )
    }

    fn decimal_check(&mut self, value: &str, status: Option<&str>) -> Result<(), String> {
        let ok = self.fresh_label("decimal.ok");
        let fail = self.fresh_label("decimal.error");
        let bad = self.fresh_tmp();
        self.emit_line(format!("  {bad} = icmp eq ptr {value}, null"));
        self.emit_line(format!("  br i1 {bad}, label %{fail}, label %{ok}"));
        self.start_block(fail);
        let payload = self.fresh_tmp();
        self.entry_allocas
            .push(format!("  {payload} = alloca %DecimalError, align 8"));
        let code = if let Some(status) = status {
            let raw = self.fresh_tmp();
            let code = self.fresh_tmp();
            self.emit_line(format!("  {raw} = load i32, ptr {status}"));
            self.emit_line(format!("  {code} = zext i32 {raw} to i64"));
            code
        } else {
            "3".into()
        };
        self.emit_line(format!("  store i64 {code}, ptr {payload}"));
        self.throw_payload(payload, "DecimalError")?;
        self.start_block(ok);
        Ok(())
    }

    pub(super) fn decimal_cast(
        &mut self,
        name: &str,
        arg: &Expr,
    ) -> Result<(String, ValType), String> {
        let (v, ty) = self.emit_expr(arg)?;
        if name == "#decimal" {
            return Ok((v, ValType::Decimal));
        }
        let out = self.fresh_tmp();
        if let Some(n) = ty.numeric() {
            let int = self.convert_number(&v, n, Numeric::I64);
            self.emit_line(format!(
                "  {out} = call ptr @naxus_decimal_from_int(i64 {int}, i32 {})",
                i32::from(n.signed())
            ));
        } else {
            self.emit_line(format!("  {out} = call ptr @naxus_decimal_parse(ptr {v})"));
            self.decimal_check(&out, None)?;
        }
        Ok((out, ValType::Decimal))
    }

    pub(super) fn decimal_binary(
        &mut self,
        op: &str,
        left: &str,
        right: &str,
    ) -> Result<(String, ValType), String> {
        if let Some(pred) = icmp_predicate(op) {
            let cmp = self.fresh_tmp();
            let bit = self.fresh_tmp();
            let out = self.fresh_tmp();
            self.emit_line(format!(
                "  {cmp} = call i32 @naxus_decimal_cmp(ptr {left}, ptr {right})"
            ));
            self.emit_line(format!("  {bit} = icmp {pred} i32 {cmp}, 0"));
            self.emit_line(format!("  {out} = zext i1 {bit} to i8"));
            return Ok((out, ValType::Bool));
        }
        self.decimal_calc(op, left, right, "0", 0)
    }

    pub(super) fn decimal_calc(
        &mut self,
        op: &str,
        left: &str,
        right: &str,
        scale: &str,
        mode: i32,
    ) -> Result<(String, ValType), String> {
        let status = if op == "/" {
            let ptr = self.fresh_tmp();
            self.entry_allocas
                .push(format!("  {ptr} = alloca i32, align 4"));
            Some(ptr)
        } else {
            None
        };
        let out = self.fresh_tmp();
        self.emit_line(format!("  {out} = call ptr @naxus_decimal_calc(i32 {}, ptr {left}, ptr {right}, i64 {scale}, i32 {mode}, ptr {})",op.as_bytes()[0],status.as_deref().unwrap_or("null")));
        if status.is_some() {
            self.decimal_check(&out, status.as_deref())?;
        }
        Ok((out, ValType::Decimal))
    }
}
