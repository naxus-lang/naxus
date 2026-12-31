//! Arithmetic has explicit widths. Never attach nsw/nuw to wrapping operators.
use super::{
    Expr, FunctionEmitter, Numeric, ValType, collection::trap_if, fcmp_predicate, icmp_predicate,
};
use std::fmt::Write;

pub(super) fn llvm(n: Numeric) -> &'static str {
    match n {
        Numeric::U8 => "i8",
        Numeric::U32 | Numeric::I32 => "i32",
        Numeric::U64 | Numeric::I64 => "i64",
        Numeric::F32 => "float",
        Numeric::F64 => "double",
    }
}
pub(super) fn declarations(out: &mut String) {
    out.push_str("declare void @naxus_console_log_u64(i64)\n");
    for (name, src) in [("f32", "float"), ("f64", "double")] {
        for (op, dst) in [
            ("fptoui", "i8"),
            ("fptoui", "i32"),
            ("fptoui", "i64"),
            ("fptosi", "i32"),
            ("fptosi", "i64"),
        ] {
            writeln!(out, "declare {dst} @llvm.{op}.sat.{dst}.{name}({src})").unwrap();
        }
    }
}

impl FunctionEmitter<'_> {
    fn instruction(&mut self, ir: String) -> String {
        let out = self.fresh_tmp();
        self.emit_line(format!("  {out} = {ir}"));
        out
    }

    pub(super) fn convert_number(&mut self, v: &str, src: Numeric, dst: Numeric) -> String {
        let (from, to) = (llvm(src), llvm(dst));
        if from == to {
            return v.into();
        }
        let op = match (src.float(), dst.float()) {
            (false, false) if src.bits() > dst.bits() => "trunc",
            (false, false) if src.signed() => "sext",
            (false, false) => "zext",
            (false, true) if src.signed() => "sitofp",
            (false, true) => "uitofp",
            (true, true) if src.bits() > dst.bits() => "fptrunc",
            (true, true) => "fpext",
            (true, false) => {
                // LLVM's plain fptosi/fptoui give poison for out-of-range values.
                let op = if dst.signed() { "fptosi" } else { "fptoui" };
                return self.instruction(format!(
                    "call {to} @llvm.{op}.sat.{to}.f{}({from} {v})",
                    src.bits()
                ));
            }
        };
        self.instruction(format!("{op} {from} {v} to {to}"))
    }

    pub(super) fn log_numeric(&mut self, n: Numeric, v: &str) {
        let (target, symbol) = if n.float() {
            (Numeric::F64, "naxus_console_log")
        } else if n.signed() {
            (Numeric::I64, "naxus_console_log_int")
        } else {
            (Numeric::U64, "naxus_console_log_u64")
        };
        let arg = self.convert_number(v, n, target);
        self.emit_line(format!("  call void @{symbol}({} {arg})", llvm(target)));
    }

    pub(super) fn numeric_call(
        &mut self,
        name: &str,
        arg: &Expr,
    ) -> Result<(String, ValType), String> {
        let (v, ty) = self.emit_expr(arg)?;
        if name == "#neg" && ty == ValType::Decimal {
            let zero = self.decimal_const("0");
            return self.decimal_binary("-", &zero, &v);
        }
        let src = ty.numeric().ok_or("数値型が必要です")?;
        if let Some(dst) = Numeric::named(name) {
            if matches!(name, "CInt" | "CUInt" | "CSize") {
                let wide = self.convert_number(&v, src, Numeric::I64);
                let valid = match (dst, src.signed()) {
                    (Numeric::I32, true) => {
                        let plus = self.instruction(format!("add i64 {wide}, 2147483648"));
                        Some(format!("icmp ule i64 {plus}, 4294967295"))
                    }
                    (Numeric::I32, false) => Some(format!("icmp ule i64 {wide}, 2147483647")),
                    (Numeric::U32, _) => Some(format!("icmp ule i64 {wide}, 4294967295")),
                    (Numeric::U64, true) => Some(format!("icmp sge i64 {wide}, 0")),
                    _ => None,
                };
                if let Some(test) = valid {
                    let ok = self.instruction(test);
                    self.branch_failure(ok, super::entry::C_INTEGER_RANGE)?;
                }
            }
            return Ok((self.convert_number(&v, src, dst), dst.ty()));
        }
        let t = llvm(src);
        let inst = match name {
            "#not" => format!("xor {t} {v}, -1"),
            "#neg" if src.float() => format!("fneg {t} {v}"),
            "#neg" => format!("sub {t} 0, {v}"),
            _ => return Err(format!("未知の演算 {name}")),
        };
        Ok((self.instruction(inst), ty))
    }

    pub(super) fn numeric_binary(
        &mut self,
        op: &str,
        n: Numeric,
        l: &str,
        rty: Numeric,
        r: &str,
    ) -> Result<(String, ValType), String> {
        let t = llvm(n);
        if let Some(pred) = icmp_predicate(op) {
            let test = if n.float() {
                format!("fcmp {} {t} {l}, {r}", fcmp_predicate(op).unwrap())
            } else {
                let pred = if n.signed() {
                    pred.into()
                } else {
                    pred.replace('s', "u")
                };
                format!("icmp {pred} {t} {l}, {r}")
            };
            let bit = self.instruction(test);
            return Ok((
                self.instruction(format!("zext i1 {bit} to i8")),
                ValType::Bool,
            ));
        }
        if matches!(op, "<<" | ">>") {
            // Check before narrowing. Unsigned comparison also catches negative counts.
            let bad = self.instruction(format!("icmp uge {} {r}, {}", llvm(rty), n.bits()));
            trap_if(self, &bad);
            let count = self.convert_number(r, rty, n);
            let inst = if op == "<<" {
                "shl"
            } else if n.signed() {
                "ashr"
            } else {
                "lshr"
            };
            return Ok((self.instruction(format!("{inst} {t} {l}, {count}")), n.ty()));
        }
        // Clock entries reject even unreachable traps. A positive int literal
        // rules out both division by zero and signed MIN / -1 overflow.
        let positive_int = n == Numeric::I64 && r.parse::<i64>().is_ok_and(|v| v > 0);
        if !n.float() && matches!(op, "/" | "%") && !positive_int {
            let mut bad = self.instruction(format!("icmp eq {t} {r}, 0"));
            if n.signed() {
                let min = -(1i128 << (n.bits() - 1));
                let a = self.instruction(format!("icmp eq {t} {l}, {min}"));
                let b = self.instruction(format!("icmp eq {t} {r}, -1"));
                let overflow = self.instruction(format!("and i1 {a}, {b}"));
                bad = self.instruction(format!("or i1 {bad}, {overflow}"));
            }
            trap_if(self, &bad);
        }
        let inst = match op {
            "+" if n.float() => "fadd",
            "-" if n.float() => "fsub",
            "*" if n.float() => "fmul",
            "/" if n.float() => "fdiv",
            "+" => "add",
            "-" => "sub",
            "*" => "mul",
            "/" if n.signed() => "sdiv",
            "/" => "udiv",
            "%" if n.signed() => "srem",
            "%" => "urem",
            "&" => "and",
            "|" => "or",
            "^" => "xor",
            _ => return Err(format!("未知の演算 {op}")),
        };
        Ok((self.instruction(format!("{inst} {t} {l}, {r}")), n.ty()))
    }
}
