//! Arrays use inline LLVM storage. A slice is an SSA pair, never an owner.
use super::{Expr, FnEmit, ValType, llvm_val_type};
use naxus_syntax::ArrayElement;

pub(super) fn layout(element: ArrayElement, len: u32) -> String {
    format!("[{len} x {}]", llvm_val_type(&element.ty()))
}

impl FnEmit<'_> {
    pub(super) fn array_destination(&mut self, element: ArrayElement, len: u32) -> String {
        if self.use_out && self.return_type == (ValType::Array { element, len }) {
            return "%nx.out".into();
        }
        let ptr = self.fresh_tmp();
        self.entry_allocas.push(format!(
            "  {ptr} = alloca {}, align 8",
            layout(element, len)
        ));
        ptr
    }

    pub(super) fn copy_array(&mut self, dst: &str, src: &str, element: ArrayElement, len: u32) {
        if dst != src && len != 0 {
            let bytes = len * element.width();
            self.emit_line(format!(
                "  call void @llvm.memcpy.p0.p0.i64(ptr {dst}, ptr {src}, i64 {bytes}, i1 false)"
            ));
        }
    }

    pub(super) fn zero_array(&mut self, args: &[String]) -> Result<(String, ValType), String> {
        let ty = naxus_syntax::sequence_type("Array", args).map_err(|e| e.to_string())?;
        let ValType::Array { element, len } = ty else {
            unreachable!()
        };
        let ptr = self.array_destination(element, len);
        let bytes = len * element.width();
        if bytes != 0 {
            self.emit_line(format!(
                "  call void @llvm.memset.p0.i64(ptr {ptr}, i8 0, i64 {bytes}, i1 false)"
            ));
        }
        Ok((ptr, ty))
    }

    pub(super) fn array_literal(&mut self, items: &[Expr]) -> Result<(String, ValType), String> {
        let (first, ty) = self.emit_expr(&items[0])?;
        let element = ArrayElement::from_type(&ty).map_err(|e| e.to_string())?;
        let len = items.len() as u32;
        let ptr = self.array_destination(element, len);
        let word = llvm_val_type(&ty);
        self.emit_line(format!("  store {word} {first}, ptr {ptr}"));
        for (i, item) in items.iter().enumerate().skip(1) {
            let (v, _) = self.emit_expr(item)?;
            let slot = self.element_ptr(&ptr, element, &i.to_string());
            self.emit_line(format!("  store {word} {v}, ptr {slot}"));
        }
        Ok((ptr, ValType::Array { element, len }))
    }

    fn element_ptr(&mut self, base: &str, element: ArrayElement, index: &str) -> String {
        let addr = self.fresh_tmp();
        let word = llvm_val_type(&element.ty());
        self.emit_line(format!(
            "  {addr} = getelementptr {word}, ptr {base}, i64 {index}"
        ));
        addr
    }

    pub(super) fn sequence_parts(
        &mut self,
        value: &str,
        ty: &ValType,
    ) -> (String, String, ArrayElement) {
        match *ty {
            ValType::Array { element, len } => (value.into(), len.to_string(), element),
            ValType::Slice(element) => {
                let base = self.fresh_tmp();
                let len = self.fresh_tmp();
                self.emit_line(format!("  {base} = extractvalue {{ ptr, i64 }} {value}, 0"));
                self.emit_line(format!("  {len} = extractvalue {{ ptr, i64 }} {value}, 1"));
                (base, len, element)
            }
            _ => unreachable!(),
        }
    }

    pub(super) fn require_bounds(&mut self, valid: &str, code: u8) -> Result<(), String> {
        let ok = self.fresh_label("bounds.ok");
        let fail = self.fresh_label("bounds.error");
        self.emit_line(format!("  br i1 {valid}, label %{ok}, label %{fail}"));
        self.start_block(fail);
        let payload = self.fresh_tmp();
        self.entry_allocas
            .push(format!("  {payload} = alloca %BoundsError, align 8"));
        self.emit_line(format!("  store i64 {code}, ptr {payload}"));
        self.throw_payload(payload, "BoundsError")?;
        self.start_block(ok);
        Ok(())
    }

    pub(super) fn checked_element(
        &mut self,
        value: &str,
        ty: &ValType,
        index: &str,
    ) -> Result<(String, ValType), String> {
        let (base, len, element) = self.sequence_parts(value, ty);
        if let (Ok(i), Ok(n)) = (index.parse::<u32>(), len.parse::<u32>()) {
            if i < n {
                return Ok((self.element_ptr(&base, element, index), element.ty()));
            }
        }
        // An unsigned comparison also rejects negative signed indices.
        let valid = self.fresh_tmp();
        self.emit_line(format!("  {valid} = icmp ult i64 {index}, {len}"));
        self.require_bounds(&valid, 1)?;
        Ok((self.element_ptr(&base, element, index), element.ty()))
    }

    pub(super) fn sequence_method(
        &mut self,
        value: &str,
        ty: &ValType,
        method: &str,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        let (base, len, element) = self.sequence_parts(value, ty);
        if method == "length" {
            return Ok((len, ValType::Int));
        }
        let [start, end] = args else {
            return Err("slice には開始位置と終了位置が必要です".into());
        };
        let (start, _) = self.emit_expr(start)?;
        let (end, _) = self.emit_expr(end)?;
        let constants = (start.parse::<u32>(), end.parse::<u32>(), len.parse::<u32>());
        if !matches!(constants, (Ok(a), Ok(b), Ok(n)) if a <= b && b <= n) {
            let ordered = self.fresh_tmp();
            let inside = self.fresh_tmp();
            let valid = self.fresh_tmp();
            self.emit_line(format!("  {ordered} = icmp ule i64 {start}, {end}"));
            self.emit_line(format!("  {inside} = icmp ule i64 {end}, {len}"));
            self.emit_line(format!("  {valid} = and i1 {ordered}, {inside}"));
            self.require_bounds(&valid, 2)?;
        }
        let ptr = self.element_ptr(&base, element, &start);
        let count = self.fresh_tmp();
        let head = self.fresh_tmp();
        let view = self.fresh_tmp();
        self.emit_line(format!("  {count} = sub i64 {end}, {start}"));
        self.emit_line(format!(
            "  {head} = insertvalue {{ ptr, i64 }} poison, ptr {ptr}, 0"
        ));
        self.emit_line(format!(
            "  {view} = insertvalue {{ ptr, i64 }} {head}, i64 {count}, 1"
        ));
        Ok((view, ValType::Slice(element)))
    }
}
