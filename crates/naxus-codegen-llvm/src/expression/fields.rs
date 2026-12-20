use super::super::*;

impl FunctionEmitter<'_> {
    pub(crate) fn emit_struct_field_load(
        &mut self,
        struct_name: &str,
        struct_ptr: &str,
        field: &str,
    ) -> Result<(String, ValType), String> {
        let (idx, fty) = {
            let di = self
                .di
                .as_ref()
                .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
            let decl = di
                .structs
                .get(struct_name)
                .ok_or_else(|| format!("struct が見つかりません: {struct_name}"))?;
            let idx = struct_field_index(decl, field, di)?;
            let fty = struct_field_val_type(di, struct_name, field)?;
            (idx, fty)
        };
        let ret_ty = fty.clone();
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr {struct_ptr}, i32 0, i32 {idx}",
            type_symbol(struct_name)
        ));
        let loaded = self.fresh_tmp();
        match fty {
            ValType::Array { .. } => return Ok((gep, ret_ty)),
            ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => {
                return Err("Slice はフィールドに保持できません".into());
            }
            ValType::Double => {
                self.emit_line(format!("  {loaded} = load double, ptr {gep}, align 8"));
            }
            ValType::Number(n) => {
                self.emit_line(format!("  {loaded} = load {}, ptr {gep}", numeric::llvm(n)))
            }
            ValType::Tag(_) | ValType::Int => {
                self.emit_line(format!("  {loaded} = load i64, ptr {gep}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  {loaded} = load i8, ptr {gep}, align 1"));
            }
            ValType::String | ValType::Decimal => {
                self.emit_line(format!("  {loaded} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Struct(_) => return Ok((gep, ret_ty)),
            ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                self.emit_line(format!("  {loaded} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Error
            | ValType::Native
            | ValType::CStr
            | ValType::CBytes
            | ValType::CStrArray
            | ValType::NativeHandle(_)
            | ValType::ClassInstance(_)
            | ValType::Object(_)
            | ValType::PgConnectionInstance => {
                return Err("struct フィールドに native / PgConnection は使えません".to_string());
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("struct フィールドに匿名 struct / void は使えません".to_string());
            }
            ValType::Nullable(inner)
                if matches!(inner.as_ref(), ValType::String | ValType::Decimal) =>
            {
                self.emit_line(format!("  {loaded} = load ptr, ptr {gep}, align 8"));
            }
            ValType::Nullable(inner) => match inner.as_ref() {
                ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                    let val_gep = self.struct_field_gep(struct_name, struct_ptr, idx as u32 + 1);
                    self.emit_line(format!(
                        "  {loaded} = load {}, ptr {val_gep}",
                        llvm_val_type(&inner)
                    ));
                }
                ValType::Struct(_) => {
                    return Err("nullable struct フィールドの読み取りは未対応です".to_string());
                }
                ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                    let val_gep = self.fresh_tmp();
                    self.emit_line(format!(
                        "  {val_gep} = getelementptr {}, ptr {struct_ptr}, i32 0, i32 {}",
                        type_symbol(struct_name),
                        idx + 1
                    ));
                    self.emit_line(format!("  {loaded} = load ptr, ptr {val_gep}, align 8"));
                }
                _ => {
                    return Err("nullable フィールドの読み取りは未対応です".to_string());
                }
            },
        }
        Ok((loaded, ret_ty))
    }

    pub(crate) fn resolve_struct_inst_name(
        &self,
        type_name: &str,
        type_args: &[String],
    ) -> Result<String, String> {
        let di = self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let decl = di
            .structs
            .get(type_name)
            .ok_or_else(|| format!("struct が見つかりません: {type_name}"))?;
        if decl.type_params.is_empty() {
            if !type_args.is_empty() {
                return Err(format!("struct `{type_name}` に型引数は付けられません"));
            }
            Ok(type_name.to_string())
        } else {
            if type_args.len() != decl.type_params.len() {
                return Err(format!(
                    "struct `{type_name}` の型引数の数が合いません（期待 {}, 得た {}）",
                    decl.type_params.len(),
                    type_args.len()
                ));
            }
            let inst = monomorph_struct_name(type_name, type_args);
            if !di.structs.contains_key(&inst) {
                return Err(format!(
                    "単態化 struct `{inst}` が DI にありません（check を通してください）"
                ));
            }
            Ok(inst)
        }
    }

    pub(crate) fn zero_struct(&mut self, name: &str, dst: &str) {
        if use_block_copy(name, self.di.expect("checked layout")) {
            self.emit_line(format!("  call void @llvm.memset.p0.i64(ptr {dst}, i8 0, i64 ptrtoint (ptr getelementptr (%{name}, ptr null, i32 1) to i64), i1 false)"));
        } else {
            self.emit_line(format!("  store %{name} zeroinitializer, ptr {dst}"));
        }
    }

    pub(crate) fn struct_destination(&mut self, name: &str) -> String {
        if self.use_out && self.return_type == ValType::Struct(name.into()) {
            return "%nx.out".into();
        }
        let tmp = self.fresh_tmp();
        self.body.alloca(format!("  {tmp} = alloca %{name}"));
        tmp
    }

    pub(crate) fn emit_struct_lit(
        &mut self,
        st_name: &str,
        fields: &[(String, Expr)],
    ) -> Result<(String, ValType), String> {
        let di = self
            .di
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let field_decls = &di
            .structs
            .get(st_name)
            .ok_or_else(|| format!("struct が見つかりません: {st_name}"))?
            .fields;
        let tmp = self.struct_destination(st_name);
        self.zero_struct(st_name, &tmp);
        let ty = ValType::Struct(st_name.to_string());
        self.own_temp(&tmp, &ty);
        let mut slot: u32 = 0;
        for field_decl in field_decls {
            let slot_start = slot;
            let slot_count = llvm_slots_for_field(field_decl, di).len() as u32;
            slot += slot_count;

            let entry = fields.iter().find(|(n, _)| n == &field_decl.name);
            let write_null = match entry {
                None => {
                    if !field_decl.nullable {
                        return Err(format!(
                            "struct リテラルにフィールド {} がありません",
                            field_decl.name
                        ));
                    }
                    true
                }
                Some((_, Expr::Null)) => {
                    if !field_decl.nullable {
                        return Err(format!(
                            "struct リテラル: {} に null は使えません",
                            field_decl.name
                        ));
                    }
                    true
                }
                Some((
                    _,
                    Expr::Ternary {
                        cond,
                        then_expr,
                        else_expr,
                    },
                )) if field_decl.nullable && matches!(**then_expr, Expr::Null) => {
                    // The zeroed destination already represents the absent field.
                    let skip = self.emit_condition_i1(cond)?;
                    let present = self.fresh_label("field.present");
                    let done = self.fresh_label("field.done");
                    self.emit_line(format!("  br i1 {skip}, label %{done}, label %{present}"));
                    self.start_block(present);
                    let mark = self.temp_mark();
                    let (v, t) = self.emit_expr(else_expr)?;
                    self.store_struct_field_value(st_name, &tmp, slot_start, field_decl, &v, &t)?;
                    self.finish_temps(mark);
                    self.emit_line(format!("  br label %{done}"));
                    self.start_block(done);
                    false
                }
                Some((_, expr)) => {
                    let (v, val_ty) = self.emit_expr(expr)?;
                    self.store_struct_field_value(
                        st_name, &tmp, slot_start, field_decl, &v, &val_ty,
                    )?;
                    false
                }
            };
            if write_null {
                self.store_struct_field_null(st_name, &tmp, slot_start, field_decl)?;
            }
        }
        Ok((tmp, ty))
    }

    pub(crate) fn struct_field_gep(&mut self, st_name: &str, base: &str, slot: u32) -> String {
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr {base}, i32 0, i32 {slot}",
            type_symbol(st_name)
        ));
        gep
    }

    fn store_struct_field_null(
        &mut self,
        st_name: &str,
        base: &str,
        slot_start: u32,
        field: &naxus_syntax::ast::StructField,
    ) -> Result<(), String> {
        if field.nullable && matches!(field.type_name.as_str(), "string" | "decimal") {
            let gep = self.struct_field_gep(st_name, base, slot_start);
            self.emit_line(format!("  store ptr null, ptr {gep}, align 8"));
            return Ok(());
        }
        if field.nullable {
            let gep_tag = self.struct_field_gep(st_name, base, slot_start);
            self.emit_line(format!("  store i8 0, ptr {gep_tag}, align 1"));
            let gep_val = self.struct_field_gep(st_name, base, slot_start + 1);
            match field.type_name.as_str() {
                "int" => self.emit_line(format!("  store i64 0, ptr {gep_val}, align 8")),
                "double" => self.emit_line(format!("  store double 0.0, ptr {gep_val}, align 8")),
                "boolean" => self.emit_line(format!("  store i8 0, ptr {gep_val}, align 1")),
                "List" | "Map" => {
                    self.emit_line(format!("  store ptr null, ptr {gep_val}, align 8"));
                }
                name if Numeric::named(name).is_some() => {
                    let ty = llvm_struct_field_type(name);
                    self.emit_line(format!("  store {ty} zeroinitializer, ptr {gep_val}"));
                }
                other => return Err(format!("未対応の nullable 型です: {other}")),
            }
            return Ok(());
        }
        Err("内部エラー: 非 nullable フィールドに null を書こうとしました".to_string())
    }

    pub(crate) fn store_struct_field_value(
        &mut self,
        st_name: &str,
        base: &str,
        slot_start: u32,
        field: &naxus_syntax::ast::StructField,
        v: &str,
        val_ty: &ValType,
    ) -> Result<(), String> {
        if matches!(
            val_ty,
            ValType::ListInstance { .. } | ValType::MapInstance { .. }
        ) && !self.take_temp(v)
        {
            return Err(format!(
                "{}.{} に借用中のコレクションを格納できません",
                st_name, field.name
            ));
        }
        if field.nullable && matches!(field.type_name.as_str(), "string" | "decimal") {
            if !matches!(val_ty, ValType::String | ValType::Decimal) {
                return Err("nullable string フィールドの型が一致しません".to_string());
            }
            let gep = self.struct_field_gep(st_name, base, slot_start);
            let dup = self.owned_string(v);
            self.emit_line(format!("  store ptr {dup}, ptr {gep}, align 8"));
            return Ok(());
        }
        if field.nullable {
            let gep_tag = self.struct_field_gep(st_name, base, slot_start);
            self.emit_line(format!("  store i8 1, ptr {gep_tag}, align 1"));
            let gep_val = self.struct_field_gep(st_name, base, slot_start + 1);
            match val_ty {
                ValType::Int | ValType::Double | ValType::Number(_) | ValType::Bool => {
                    self.emit_line(format!(
                        "  store {} {v}, ptr {gep_val}",
                        llvm_val_type(val_ty)
                    ));
                }
                ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                    self.emit_line(format!("  store ptr {v}, ptr {gep_val}, align 8"));
                }
                _ => return Err("nullable フィールドの型が一致しません".to_string()),
            }
            return Ok(());
        }
        let gep = self.struct_field_gep(st_name, base, slot_start);
        match val_ty {
            ValType::Array { element, len } => self.copy_array(&gep, v, *element, *len),
            ValType::View(_)
            | ValType::Ref(_)
            | ValType::MutRef(_)
            | ValType::Ptr(_)
            | ValType::Slice(_) => {
                return Err("Slice はフィールドに保持できません".into());
            }
            ValType::Double => {
                self.emit_line(format!("  store double {v}, ptr {gep}, align 8"));
            }
            ValType::Number(n) => {
                self.emit_line(format!("  store {} {v}, ptr {gep}", numeric::llvm(*n)))
            }
            ValType::Tag(_) | ValType::Int => {
                self.emit_line(format!("  store i64 {v}, ptr {gep}, align 8"));
            }
            ValType::Bool => {
                self.emit_line(format!("  store i8 {v}, ptr {gep}, align 1"));
            }
            ValType::String | ValType::Decimal => {
                let dup = self.owned_string(v);
                self.emit_line(format!("  store ptr {dup}, ptr {gep}, align 8"));
            }
            ValType::Struct(nested_name) => {
                if field.type_name != *nested_name {
                    return Err(format!(
                        "フィールド {} の型が一致しません（期待 {}, 得た {nested_name}）",
                        field.name, field.type_name
                    ));
                }
                if self.take_temp(v) {
                    self.move_into_field(st_name, base, slot_start, v, nested_name);
                } else {
                    let copy = self.fresh_tmp();
                    self.body
                        .alloca(format!("  {copy} = alloca %{nested_name}"));
                    self.emit_copy_struct_all_fields(&copy, v, nested_name)?;
                    self.move_into_field(st_name, base, slot_start, &copy, nested_name);
                }
            }
            ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                self.emit_line(format!("  store ptr {v}, ptr {gep}, align 8"));
            }
            ValType::Error
            | ValType::Native
            | ValType::CStr
            | ValType::CBytes
            | ValType::CStrArray
            | ValType::NativeHandle(_)
            | ValType::ClassInstance(_)
            | ValType::Object(_)
            | ValType::PgConnectionInstance
            | ValType::Nullable(_) => {
                return Err("struct リテラルに未対応のフィールド型です".to_string());
            }
            ValType::AnonStruct(_) | ValType::Void => {
                return Err("struct リテラルに匿名 struct / void は使えません".to_string());
            }
        }
        Ok(())
    }

    pub(crate) fn this_field_address(&mut self, field: &str) -> Result<(String, ValType), String> {
        let Some(ctx) = self.method_ctx.as_ref() else {
            return Err("フィールド参照はクラスメソッド内のみです".to_string());
        };
        let (index, type_name) = ctx
            .fields
            .get(field)
            .ok_or_else(|| format!("未知のフィールドです: {field}"))?
            .clone();
        let owner = ctx.class_name.clone();
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr %this, i32 0, i32 {index}",
            type_symbol(&owner)
        ));
        Ok((gep, class_field_val_type(&type_name)))
    }

    pub(crate) fn emit_field_ptr(
        &mut self,
        object: &Expr,
        field: &str,
    ) -> Result<(String, ValType), String> {
        if !matches!(object, Expr::This) {
            return Err("this.x のみ対応しています".to_string());
        }
        let (addr, ty) = self.this_field_address(field)?;
        Ok((self.load_local(&addr, &ty), ty))
    }

    pub(crate) fn emit_class_field_load(
        &mut self,
        class_name: &str,
        inst_ptr: &str,
        field: &str,
    ) -> Result<(String, ValType), String> {
        let di = self
            .di
            .as_ref()
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let class = di
            .classes
            .get(class_name)
            .ok_or_else(|| format!("クラスが見つかりません: {class_name}"))?;
        let (index, field_ty) = class
            .instance_fields
            .iter()
            .enumerate()
            .find(|(_, f)| f.name == field)
            .map(|(i, f)| (i as u32, f.type_name.as_str()))
            .or_else(|| {
                let base = class.instance_fields.len() as u32;
                class
                    .ctor_params
                    .iter()
                    .enumerate()
                    .find(|(_, p)| p.name == field)
                    .map(|(i, p)| (base + i as u32, p.type_name.as_str()))
            })
            .ok_or_else(|| format!("未知のフィールドです: {field}"))?;
        let gep = self.fresh_tmp();
        self.emit_line(format!(
            "  {gep} = getelementptr {}, ptr {inst_ptr}, i32 0, i32 {index}",
            type_symbol(class_name)
        ));
        let ty = class_field_val_type(field_ty);
        Ok((self.load_local(&gep, &ty), ty))
    }
}
