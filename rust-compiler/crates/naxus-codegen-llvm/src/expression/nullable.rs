use super::super::*;

impl FunctionEmitter<'_> {
    pub(crate) fn declare_nullable_local(
        &mut self,
        name: &str,
        inner: &ValType,
        init: &str,
    ) -> Result<(), String> {
        match inner {
            ValType::String | ValType::Decimal => {
                let init = self.owned_string(init);
                let ptr = self.fresh_tmp();
                self.body.alloca(format!("  {ptr} = alloca ptr, align 8"));
                self.emit_line(format!("  store ptr {init}, ptr {ptr}, align 8"));
                self.own_string_slot(name, &ptr);
                self.local_allocas.insert(
                    name.to_string(),
                    (ptr, ValType::Nullable(Box::new(inner.clone()))),
                );
            }
            ValType::Struct(struct_name) => {
                self.take_temp(init);
                self.track_owner(name, init, ValType::Struct(struct_name.clone()));
                self.local_allocas.insert(
                    name.to_string(),
                    (
                        init.to_string(),
                        ValType::Nullable(Box::new(ValType::Struct(struct_name.clone()))),
                    ),
                );
            }
            ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                self.local_allocas.insert(
                    name.to_string(),
                    (init.to_string(), ValType::Nullable(Box::new(inner.clone()))),
                );
            }
            ValType::NativeHandle(_) | ValType::CStr | ValType::CBytes => {
                if matches!(inner, ValType::NativeHandle(_)) {
                    self.take_temp(init);
                    self.track_owner(name, init, inner.clone());
                }
                self.local_allocas.insert(
                    name.into(),
                    (init.into(), ValType::Nullable(Box::new(inner.clone()))),
                );
            }
            _ => return Err("この nullable 型は let に使えません".to_string()),
        }
        Ok(())
    }

    pub(crate) fn load_nullable_local(&mut self, ptr: &str, inner: &ValType) -> String {
        match inner {
            ValType::String | ValType::Decimal => self.load_local(ptr, &ValType::String),
            ValType::Struct(_) | ValType::NativeHandle(_) | ValType::CStr | ValType::CBytes => {
                ptr.to_string()
            }
            ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                self.load_optional_payload(ptr, inner)
            }
            _ => ptr.to_string(),
        }
    }

    fn nullable_local_tag(&mut self, ptr: &str, inner: &ValType) -> String {
        match inner {
            ValType::String | ValType::Decimal => self.load_local(ptr, &ValType::String),
            ValType::Struct(_) | ValType::NativeHandle(_) | ValType::CStr | ValType::CBytes => {
                ptr.to_string()
            }
            _ => {
                let field = self.fresh_tmp();
                let tag = self.fresh_tmp();
                let llvm = optional_payload(inner);
                self.emit_line(format!(
                    "  {field} = getelementptr {{ i8, {llvm} }}, ptr {ptr}, i32 0, i32 0"
                ));
                self.emit_line(format!("  {tag} = load i8, ptr {field}, align 1"));
                tag
            }
        }
    }

    pub(crate) fn nullable_compare_operand(&mut self, ptr: &str, ty: &ValType) -> String {
        match ty {
            ValType::Nullable(inner)
                if matches!(
                    inner.as_ref(),
                    ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool
                ) =>
            {
                self.nullable_local_tag(ptr, inner)
            }
            _ => ptr.to_string(),
        }
    }

    fn load_optional_payload(&mut self, ptr: &str, inner: &ValType) -> String {
        let field = self.fresh_tmp();
        let value = self.fresh_tmp();
        let llvm = optional_payload(inner);
        self.emit_line(format!(
            "  {field} = getelementptr {{ i8, {llvm} }}, ptr {ptr}, i32 0, i32 1"
        ));
        self.emit_line(format!("  {value} = load {llvm}, ptr {field}, align 8"));
        if let ValType::Number(n) = inner {
            self.convert_number(
                &value,
                if n.float() {
                    Numeric::F64
                } else {
                    Numeric::I64
                },
                *n,
            )
        } else {
            value
        }
    }

    pub(crate) fn emit_nullable_tag_expr(
        &mut self,
        expr: &Expr,
    ) -> Result<Option<(String, ValType)>, String> {
        if let Expr::Variable { name, .. } = expr {
            if let Some((ptr, ValType::Nullable(inner))) = self.local_allocas.get(name).cloned() {
                let tag = self.nullable_local_tag(&ptr, inner.as_ref());
                return Ok(Some((tag, ValType::Nullable(inner))));
            }
            if let Some(fty @ ValType::Nullable(inner)) = self.param_val_types.get(name) {
                let tag = match inner.as_ref() {
                    ValType::String | ValType::Decimal => format!("%{name}"),
                    ValType::Int
                    | ValType::Number(_)
                    | ValType::Double
                    | ValType::Bool
                    | ValType::ListInstance { .. }
                    | ValType::MapInstance { .. } => format!("%{name}_tag"),
                    _ => return Ok(None),
                };
                return Ok(Some((tag, fty.clone())));
            }
        }
        let Expr::Field { object, field } = expr else {
            return Ok(None);
        };
        let (obj, obj_ty) = self.emit_expr(object)?;
        let ValType::Struct(struct_name) = obj_ty else {
            return Ok(None);
        };
        let di = self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let fty = struct_field_val_type(di, &struct_name, field)?;
        let ValType::Nullable(inner) = fty.clone() else {
            return Ok(None);
        };
        let decl = di.structs.get(&struct_name).expect("struct");
        let idx = struct_field_index(decl, field, di)?;
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr {obj}, i32 0, i32 {idx}",
            type_symbol(&struct_name)
        ));
        let tag = self.fresh_tmp();
        match inner.as_ref() {
            ValType::String | ValType::Decimal => {
                self.emit_line(format!("  {tag} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                self.emit_line(format!("  {tag} = load i8, ptr {gep}, align 1"));
            }
            ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                self.emit_line(format!("  {tag} = load i8, ptr {gep}, align 1"));
            }
            _ => return Ok(None),
        }
        Ok(Some((tag, fty)))
    }

    pub(crate) fn emit_nullable_null_compare(
        &mut self,
        op: &str,
        ptr_v: &str,
        ty: &ValType,
    ) -> Result<(String, ValType), String> {
        let inner = match ty {
            ValType::Native => ty,
            ValType::Nullable(inner) => inner.as_ref(),
            _ => return Err("null と比較できるのは native / nullable 型のみです".to_string()),
        };
        let cmp = self.fresh_tmp();
        let pred = if op == "==" { "eq" } else { "ne" };
        match inner {
            ValType::Decimal
            | ValType::String
            | ValType::Native
            | ValType::Struct(_)
            | ValType::NativeHandle(_)
            | ValType::CStr
            | ValType::CBytes => {
                self.emit_line(format!("  {cmp} = icmp {pred} ptr {ptr_v}, null"));
            }
            ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                self.emit_line(format!("  {cmp} = icmp {pred} i8 {ptr_v}, 0"));
            }
            ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                self.emit_line(format!("  {cmp} = icmp {pred} i8 {ptr_v}, 0"));
            }
            _ => {
                return Err("null 比較は nullable プリミティブのみ対応です".to_string());
            }
        }
        let out = self.fresh_tmp();
        self.emit_line(format!("  {out} = zext i1 {cmp} to i8"));
        Ok((out, ValType::Bool))
    }
}
