use super::super::*;

impl FunctionEmitter<'_> {
    pub(crate) fn declare_local(&mut self, name: &str, init: Option<&Expr>) -> Result<(), String> {
        let (init_val, ty) = if let Some(init_expr) = init {
            self.emit_expr(init_expr)?
        } else {
            (String::new(), ValType::Double)
        };
        if name.starts_with("flow.")
            && ty == ValType::String
            && matches!(init, Some(Expr::Index { .. }))
        {
            self.require_allocation(&init_val)?;
        }
        if let Some(frame) = self.flow.group.as_ref().and_then(|g| g.dynamic.as_ref()) {
            if !matches!(ty, ValType::Int | ValType::Bool | ValType::Double) {
                return Err("可変長 Task のローカルはスカラーにしてください".into());
            }
            if let Some(slot) = frame.slots.get(name).cloned() {
                self.local_allocas
                    .insert(name.into(), (slot.clone(), ty.clone()));
                if init.is_some() {
                    self.store_val(&slot, ty, &init_val)?;
                }
                return Ok(());
            }
        }
        if matches!(ty, ValType::NativeHandle(_)) {
            self.take_temp(&init_val);
            self.track_owner(name, &init_val, ty.clone());
        }
        let ptr = self.fresh_tmp();
        if let Some((id, count, dispatch)) = self.flow.group.as_ref().and_then(|g| g.batch) {
            let scalar = match ty {
                ValType::Int => "i64",
                ValType::Bool => "i8",
                _ => return Err("共有する Task のローカルには int / boolean が必要です".into()),
            };
            // The input slot belongs to this lane until completion.
            // Its parameter can use the same storage, even across yields.
            let input = match init {
                Some(Expr::Call { callee, args }) if callee == naxus_syntax::resume::LOAD => {
                    let Some(Expr::Variable { name, .. }) = args.first() else {
                        return Err("invalid lane input".into());
                    };
                    Some(
                        self.local_allocas
                            .get(name)
                            .ok_or("missing lane input")?
                            .0
                            .clone(),
                    )
                }
                _ => None,
            };
            let storage = input.clone().unwrap_or_else(|| {
                self.body.alloca(format!(
                    "  {ptr}.lanes = alloca [{count} x {scalar}], align 8"
                ));
                format!("{ptr}.lanes")
            });
            // Reload the lane address on every dispatch, including resumes.
            let insts = self.body.instructions(dispatch);
            insts.insert(
                insts.len() - 1,
                format!("  {ptr} = getelementptr {scalar}, ptr {storage}, i64 %async.{id}.index"),
            );
            self.local_allocas
                .insert(name.into(), (ptr.clone(), ty.clone()));
            if init.is_some() && input.is_none() {
                self.store_val(&ptr, ty, &init_val)?;
            }
            return Ok(());
        }
        match ty {
            ValType::Array { element, len } => {
                let local = if init.is_some_and(|expr| {
                    naxus_syntax::ownership::binding(expr, &ty)
                        == naxus_syntax::ownership::Action::Move
                }) {
                    init_val
                } else {
                    let dst = self.array_destination(element, len);
                    self.copy_array(&dst, &init_val, element, len);
                    dst
                };
                self.local_allocas.insert(name.into(), (local, ty));
                return Ok(());
            }
            ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => {
                self.local_allocas.insert(name.into(), (init_val, ty));
                return Ok(());
            }
            ValType::Double => {
                self.body
                    .alloca(format!("  {ptr} = alloca double, align 8"));
            }
            ValType::Tag(_) | ValType::Int | ValType::Number(_) => {
                self.body
                    .alloca(format!("  {ptr} = alloca {}, align 8", llvm_val_type(&ty)));
            }
            ValType::Bool => {
                self.body.alloca(format!("  {ptr} = alloca i8, align 1"));
            }
            ValType::String | ValType::Decimal => {
                self.body.alloca(format!("  {ptr} = alloca ptr, align 8"));
                let owned = self.owned_string(&init_val);
                if (self.flow.events || name.starts_with("flow.")) && owned != init_val {
                    self.require_allocation(&owned)?;
                }
                self.emit_line(format!("  store ptr {owned}, ptr {ptr}, align 8"));
                self.own_string_slot(name, &ptr);
                self.local_allocas.insert(name.into(), (ptr, ty));
                return Ok(());
            }
            ValType::Struct(_)
            | ValType::Object(_)
            | ValType::MapInstance { .. }
            | ValType::ListInstance { .. } => {
                let expr = init.ok_or("所有値には初期化式が必要です")?;
                self.bind_aggregate(name, expr, &init_val, &ty);
                let saved = if self.flow.group.is_some() && !matches!(ty, ValType::Struct(_)) {
                    // A suspended task can be reached directly from the dispatch block.
                    // Keep the pointer in the parent frame instead of an SSA register.
                    let slot = format!("%async.saved.{}", self.body.next_tmp());
                    self.body.alloca(format!("  {slot} = alloca ptr, align 8"));
                    self.emit_line(format!("  store ptr {init_val}, ptr {slot}, align 8"));
                    slot
                } else {
                    init_val
                };
                self.local_allocas.insert(name.into(), (saved, ty));
                return Ok(());
            }
            ValType::Error
            | ValType::Native
            | ValType::CStr
            | ValType::CBytes
            | ValType::CStrArray
            | ValType::NativeHandle(_)
            | ValType::ClassInstance(_) => {
                self.body.alloca(format!("  {ptr} = alloca ptr, align 8"));
            }
            ValType::PgConnectionInstance => {
                if self.take_temp(&init_val) {
                    self.track_owner(name, &init_val, ty.clone());
                }
                self.local_allocas.insert(name.into(), (init_val, ty));
                return Ok(());
            }
            ValType::Nullable(inner) => {
                return self.declare_nullable_local(name, inner.as_ref(), &init_val);
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("匿名 struct / void は let に使えません".to_string());
            }
        }
        self.local_allocas
            .insert(name.to_string(), (ptr.clone(), ty.clone()));
        if init.is_some() {
            self.store_val(&ptr, ty, &init_val)?;
        }
        Ok(())
    }

    pub(crate) fn store_val(&mut self, ptr: &str, ty: ValType, val: &str) -> Result<(), String> {
        match ty {
            ValType::Double => {
                self.emit_line(format!("  store double {val}, ptr {ptr}, align 8"));
            }
            ValType::Number(n) => {
                self.emit_line(format!("  store {} {val}, ptr {ptr}", numeric::llvm(n)))
            }
            ValType::Tag(_) | ValType::Int => {
                self.emit_line(format!("  store i64 {val}, ptr {ptr}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  store i8 {val}, ptr {ptr}, align 1"));
            }
            ValType::String | ValType::Decimal => {
                let dup = self.fresh_tmp();
                self.emit_line(format!("  {dup} = call ptr @naxus_string_dup(ptr {val})"));
                self.emit_line(format!("  store ptr {dup}, ptr {ptr}, align 8"));
            }
            ValType::Array { element, len } => self.copy_array(ptr, val, element, len),
            ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => {
                return Err("Slice は再代入できません".into());
            }
            ValType::Struct(struct_name) => {
                self.emit_copy_struct_all_fields(ptr, val, &struct_name)?;
            }
            ValType::Error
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
                self.emit_line(format!("  store ptr {val}, ptr {ptr}, align 8"));
            }
            ValType::Nullable(_) => {
                return Err("nullable への代入は MVP 未対応です".to_string());
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("匿名 struct / void は store できません".to_string());
            }
        }
        Ok(())
    }

    pub(crate) fn emit_copy_struct_all_fields(
        &mut self,
        dest: &str,
        src: &str,
        struct_name: &str,
    ) -> Result<(), String> {
        self.emit_line(format!(
            "  call void @nx.copy.{struct_name}(ptr {dest}, ptr {src})"
        ));
        Ok(())
    }

    pub(crate) fn load_local(&mut self, ptr: &str, ty: &ValType) -> String {
        let tmp = self.fresh_tmp();
        match ty {
            ValType::Double => {
                self.emit_line(format!("  {tmp} = load double, ptr {ptr}, align 8"));
            }
            ValType::Number(n) => {
                self.emit_line(format!("  {tmp} = load {}, ptr {ptr}", numeric::llvm(*n)))
            }
            ValType::Tag(_) | ValType::Int => {
                self.emit_line(format!("  {tmp} = load i64, ptr {ptr}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  {tmp} = load i8, ptr {ptr}, align 1"));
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
                self.emit_line(format!("  {tmp} = load ptr, ptr {ptr}, align 8"));
            }
            ValType::Struct(_)
            | ValType::Array { .. }
            | ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => {
                return ptr.to_string();
            }
            ValType::Nullable(inner)
                if matches!(
                    inner.as_ref(),
                    ValType::String | ValType::Decimal | ValType::NativeHandle(_)
                ) =>
            {
                self.emit_line(format!("  {tmp} = load ptr, ptr {ptr}, align 8"));
            }
            ValType::Nullable(_) => {
                return ptr.to_string();
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return ptr.to_string();
            }
        }
        tmp
    }
}
