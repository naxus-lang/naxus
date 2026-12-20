use super::super::*;

impl FunctionEmitter<'_> {
    pub(crate) fn emit_ternary(
        &mut self,
        cond: &Expr,
        then_expr: &Expr,
        else_expr: &Expr,
    ) -> Result<(String, ValType), String> {
        let cmp = self.emit_condition_i1(cond)?;
        let then_label = self.fresh_label("then");
        let else_label = self.fresh_label("else");
        let merge_label = self.fresh_label("ifcont");
        self.emit_line(format!(
            "  br i1 {cmp}, label %{then_label}, label %{else_label}"
        ));
        let mark = self.temp_mark();
        self.start_block(then_label.clone());
        let (then_val, val_ty) = self.emit_branch_value(then_expr)?;
        let then_temps = self.branch_temps(mark);
        let then_label = self.body.label().to_owned();
        self.emit_line(format!("  br label %{merge_label}"));
        self.start_block(else_label.clone());
        let (else_val, else_ty) = self.emit_branch_value(else_expr)?;
        let else_temps = self.branch_temps(mark);
        let else_label = self.body.label().to_owned();
        if val_ty != else_ty {
            return Err("三項演算子の両分支の型が一致しません".to_string());
        }
        self.emit_line(format!("  br label %{merge_label}"));
        self.start_block(merge_label.clone());
        self.merge_temps(then_temps, &then_label, &else_label);
        self.merge_temps(else_temps, &else_label, &then_label);
        let phi = self.fresh_tmp();
        match val_ty {
            ValType::Double => {
                self.emit_line(format!(
                    "  {phi} = phi double [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]"
                ));
            }
            ValType::Array { .. }
            | ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_)
            | ValType::Tag(_)
            | ValType::Int
            | ValType::Number(_) => {
                self.emit_line(format!(
                    "  {phi} = phi {} [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]",
                    llvm_val_type(&val_ty)
                ));
            }
            ValType::Bool => {
                self.emit_line(format!(
                    "  {phi} = phi i8 [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]"
                ));
            }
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
            | ValType::PgConnectionInstance => {
                self.emit_line(format!(
                    "  {phi} = phi ptr [ {then_val}, %{then_label} ], [ {else_val}, %{else_label} ]"
                ));
            }
            ValType::Struct(_) => {
                return Err("三項演算子に struct は使えません（MVP）".to_string());
            }
            ValType::Nullable(_) => {
                return Err("三項演算子に nullable は使えません（MVP）".to_string());
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("三項演算子に匿名 struct / void は使えません".to_string());
            }
        }
        Ok((phi, val_ty))
    }

    pub(crate) fn emit_binary(
        &mut self,
        op: &str,
        left: &Expr,
        right: &Expr,
    ) -> Result<(String, ValType), String> {
        if matches!(op, "==" | "!=") && (matches!(left, Expr::Null) || matches!(right, Expr::Null))
        {
            let value = if matches!(left, Expr::Null) {
                right
            } else {
                left
            };
            if let Some((tag, ty)) = self.emit_nullable_tag_expr(value)? {
                return self.emit_nullable_null_compare(op, &tag, &ty);
            }
            let (ptr, ty) = self.emit_expr(value)?;
            if matches!(ty, ValType::Ptr(_)) {
                return self.emit_nullable_null_compare(op, &ptr, &ValType::Native);
            }
            let tag = self.nullable_compare_operand(&ptr, &ty);
            return self.emit_nullable_null_compare(op, &tag, &ty);
        }
        let (lhs, lt) = self.emit_expr(left)?;
        let (rhs, rt) = self.emit_expr(right)?;
        if lt == ValType::Decimal && rt == lt {
            return self.decimal_binary(op, &lhs, &rhs);
        }
        if op == "+" && lt == ValType::String && rt == ValType::String {
            let result = self.fresh_tmp();
            self.emit_line(format!(
                "  {result} = call ptr @naxus_string_concat(ptr {lhs}, ptr {rhs})"
            ));
            self.require_allocation(&result)?;
            return Ok((result, ValType::String));
        }
        if matches!(op, "==" | "!=") && lt == ValType::String && rt == ValType::String {
            let eq = self.fresh_tmp();
            self.emit_line(format!(
                "  {eq} = call double @naxus_string_eq(ptr {lhs}, ptr {rhs})"
            ));
            if op == "==" {
                return Ok((eq, ValType::Double));
            }
            let one = self.fresh_tmp();
            self.emit_line(format!("  {one} = fadd double 0.0, 1.0"));
            let tmp = self.fresh_tmp();
            self.emit_line(format!("  {tmp} = fsub double {one}, {eq}"));
            return Ok((tmp, ValType::Double));
        }
        if matches!(lt, ValType::Bool | ValType::Tag(_)) && rt == lt {
            if !matches!(op, "==" | "!=") {
                return Err("boolean では == と != のみ使えます".to_string());
            }
            let cmp = self.fresh_tmp();
            let pred = if op == "==" { "eq" } else { "ne" };
            self.emit_line(format!(
                "  {cmp} = icmp {pred} {} {lhs}, {rhs}",
                llvm_val_type(&lt)
            ));
            let out = self.fresh_tmp();
            self.emit_line(format!("  {out} = zext i1 {cmp} to i8"));
            return Ok((out, ValType::Bool));
        }
        if let (Some(a), Some(b)) = (lt.numeric(), rt.numeric()) {
            if a != Numeric::F64 {
                return self.numeric_binary(op, a, &lhs, b, &rhs);
            }
        }
        if let Some(pred) = fcmp_predicate(op) {
            let cmp = self.fresh_tmp();
            self.emit_line(format!("  {cmp} = fcmp {pred} double {lhs}, {rhs}"));
            let tmp = self.fresh_tmp();
            self.emit_line(format!("  {tmp} = uitofp i1 {cmp} to double"));
            return Ok((tmp, ValType::Double));
        }
        let inst = match op {
            "+" => "fadd",
            "-" => "fsub",
            "*" => "fmul",
            "/" => "fdiv",
            _ => return Err("未対応の二項演算子です".to_string()),
        };
        let tmp = self.fresh_tmp();
        self.emit_line(format!("  {tmp} = {inst} double {lhs}, {rhs}"));
        Ok((tmp, ValType::Double))
    }

    pub(crate) fn emit_condition_i1(&mut self, cond: &Expr) -> Result<String, String> {
        let mark = self.temp_mark();
        let (v, ty) = self.emit_expr(cond)?;
        let cmp = self.fresh_tmp();
        match ty {
            ValType::Bool => {
                self.emit_line(format!("  {cmp} = icmp ne i8 {v}, 0"));
            }
            ValType::Number(n) if n.float() => {
                self.emit_line(format!("  {cmp} = fcmp one float {v}, 0.0"))
            }
            ValType::Number(n) => {
                self.emit_line(format!("  {cmp} = icmp ne {} {v}, 0", numeric::llvm(n)))
            }
            ValType::Int => {
                self.emit_line(format!("  {cmp} = icmp ne i64 {v}, 0"));
            }
            ValType::Double => {
                self.emit_line(format!(
                    "  {cmp} = fcmp one double {v}, {}",
                    format_float(0.0)
                ));
            }
            _ => {
                return Err("条件式は double / int / boolean である必要があります".to_string());
            }
        }
        self.finish_temps(mark);
        Ok(cmp)
    }
}
pub(crate) fn icmp_predicate(op: &str) -> Option<&'static str> {
    match op {
        "==" => Some("eq"),
        "!=" => Some("ne"),
        "<" => Some("slt"),
        ">" => Some("sgt"),
        "<=" => Some("sle"),
        ">=" => Some("sge"),
        _ => None,
    }
}

pub(crate) fn fcmp_predicate(op: &str) -> Option<&'static str> {
    match op {
        "<" => Some("olt"),
        ">" => Some("ogt"),
        "<=" => Some("ole"),
        ">=" => Some("oge"),
        "==" => Some("oeq"),
        "!=" => Some("one"),
        _ => None,
    }
}
