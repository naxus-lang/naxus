use super::{Expr, FunctionEmitter, ValType};
use naxus_syntax::StringMethod;

pub(super) fn declarations(out: &mut String) {
    out.push_str(
        "declare i64 @naxus_string_length(ptr, ptr)
declare i64 @naxus_string_bytes(ptr)
declare ptr @naxus_string_char_at(ptr, i64, ptr)
declare ptr @naxus_string_concat(ptr, ptr)
declare i64 @naxus_string_code_point_at(ptr, i64, ptr)
declare i64 @naxus_string_byte_offset(ptr, i64, ptr)
declare i64 @naxus_string_scalar_index(ptr, i64, ptr)
declare ptr @naxus_string_substring(ptr, i64, i64, ptr)
declare i64 @naxus_string_index_of(ptr, ptr)
declare i64 @naxus_string_starts_with(ptr, ptr)
declare i64 @naxus_string_ends_with(ptr, ptr)
",
    );
}

impl FunctionEmitter<'_> {
    // Only immutable string parameters live long enough to reuse a cursor.
    // Reading ahead to classify a token must not invalidate its start position.
    fn string_cursor(&mut self, p: &str, substring: bool) -> String {
        let Some(name) = p
            .strip_prefix('%')
            .filter(|n| self.param_val_types.get(*n) == Some(&ValType::String))
        else {
            return "null".into();
        };
        let key = (name.to_owned(), substring);
        if let Some(slot) = self.string_cursors.get(&key) {
            return slot.clone();
        }
        let slot = self.fresh_tmp();
        self.body.alloca(format!(
            "  {slot} = alloca [3 x i64], align 8\n  store [3 x i64] zeroinitializer, ptr {slot}"
        ));
        self.string_cursors.insert(key, slot.clone());
        slot
    }

    pub(super) fn string_method(
        &mut self,
        p: &str,
        method: &str,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        use StringMethod::*;
        let op = StringMethod::named(method)
            .ok_or_else(|| format!("未知の string メソッド {method}"))?;
        let r = self.fresh_tmp();
        match op {
            Length => {
                let cache = self.string_cursor(p, false);
                self.emit_line(format!(
                    "  {r} = call i64 @naxus_string_length(ptr {p}, ptr {cache})"
                ));
            }
            ByteLength => self.emit_line(format!("  {r} = call i64 @naxus_string_bytes(ptr {p})")),
            CharAt | CodePointAt | ByteOffset | ScalarIndex => {
                let index = self.emit_expr(&args[0])?.0;
                let cache = self.string_cursor(p, false);
                let (ret, func) = match op {
                    CharAt => ("ptr", "char_at"),
                    CodePointAt => ("i64", "code_point_at"),
                    ByteOffset => ("i64", "byte_offset"),
                    ScalarIndex => ("i64", "scalar_index"),
                    _ => unreachable!(),
                };
                self.emit_line(format!(
                    "  {r} = call {ret} @naxus_string_{func}(ptr {p}, i64 {index}, ptr {cache})"
                ));
                if op == CharAt {
                    return Ok((r, ValType::String));
                }
            }
            Substring => {
                let start = self.emit_expr(&args[0])?.0;
                let end = self.emit_expr(&args[1])?.0;
                let cache = self.string_cursor(p, true);
                self.emit_line(format!("  {r} = call ptr @naxus_string_substring(ptr {p}, i64 {start}, i64 {end}, ptr {cache})"));
                let valid = self.fresh_tmp();
                self.emit_line(format!("  {valid} = icmp ne ptr {r}, null"));
                self.require_bounds(&valid, 2)?;
                return Ok((r, ValType::String));
            }
            IndexOf | Contains | StartsWith | EndsWith => {
                let needle = self.emit_expr(&args[0])?.0;
                let func = match op {
                    StartsWith => "starts_with",
                    EndsWith => "ends_with",
                    _ => "index_of",
                };
                self.emit_line(format!(
                    "  {r} = call i64 @naxus_string_{func}(ptr {p}, ptr {needle})"
                ));
                if op != IndexOf {
                    let bit = self.fresh_tmp();
                    let result = self.fresh_tmp();
                    let pred = if op == Contains { "sge" } else { "ne" };
                    self.emit_line(format!("  {bit} = icmp {pred} i64 {r}, 0"));
                    self.emit_line(format!("  {result} = zext i1 {bit} to i8"));
                    return Ok((result, ValType::Bool));
                }
            }
        }
        Ok((r, ValType::Int))
    }
}
