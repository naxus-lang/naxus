//! Produce addresses directly. In particular, do not materialize a copied List row.
use super::{
    Expr, FunctionEmitter, ValType as V, collection, llvm_val_type, struct_field_index,
    struct_field_val_type,
};
impl FunctionEmitter<'_> {
    fn place_address(&mut self, e: &Expr) -> Result<(String, V), String> {
        match e {
            Expr::Variable { name, .. } => {
                let (p, t) = if let Some(v) = self.local_allocas.get(name) {
                    v.clone()
                } else {
                    self.emit_expr(e)?
                };
                Ok((
                    p,
                    match t {
                        V::Ref(t) | V::MutRef(t) => *t,
                        t => t,
                    },
                ))
            }
            Expr::Field { object, field } => {
                let (p, V::Struct(n)) = self.place_address(object)? else {
                    return Err("参照先が struct ではありません".into());
                };
                let di = self.di.ok_or("参照先の型がありません")?;
                let slot = struct_field_index(&di.structs[&n], field, di)?;
                let t = struct_field_val_type(di, &n, field)?;
                Ok((self.struct_field_gep(&n, &p, slot), t))
            }
            Expr::Index { object, index } => {
                let (p, t) = self.emit_expr(object)?;
                let t = match t {
                    V::Ref(t) | V::MutRef(t) => *t,
                    t => t,
                };
                let (i, _) = self.emit_expr(index)?;
                if let V::ListInstance {
                    element_type: n, ..
                } = t
                {
                    let len = collection::list_len(self, &p, &n);
                    let ok = self.fresh_tmp();
                    self.emit_line(format!("  {ok} = icmp ult i64 {i}, {len}"));
                    self.require_bounds(&ok, 1)?;
                    return Ok((
                        collection::list_element_ptr(self, &p, &i, &n)?,
                        V::Struct(n),
                    ));
                }
                self.checked_element(&p, &t, &i)
            }
            Expr::Call { callee, args } if matches!(callee.as_str(), "#deref" | "#rawRead") => {
                let (p, t) = self.emit_expr(&args[0])?;
                match t {
                    V::Ref(t) | V::MutRef(t) | V::Ptr(t) => Ok((p, *t)),
                    _ => Err("参照型が必要です".into()),
                }
            }
            _ => Err("参照先のアドレスを取得できません".into()),
        }
    }
    pub(super) fn reference_op(&mut self, op: &str, args: &[Expr]) -> Result<(String, V), String> {
        match op {
            "#ref" | "#mut" => {
                let (p, t) = self.place_address(&args[0])?;
                Ok((
                    p,
                    if op == "#ref" {
                        V::Ref(Box::new(t))
                    } else {
                        V::MutRef(Box::new(t))
                    },
                ))
            }
            "#setField" | "#store" => {
                let (p, t) = self.place_address(&args[0])?;
                let (v, _) = self.emit_expr(&args[1])?;
                self.store_val(&p, t, &v)?;
                Ok(("0".into(), V::Void))
            }
            "#deref" | "#rawRead" => {
                let (p, t) = self.emit_expr(&args[0])?;
                let (V::Ref(t) | V::MutRef(t) | V::Ptr(t)) = t else {
                    return Err("参照が必要です".into());
                };
                Ok((self.load_local(&p, &t), *t))
            }
            "#addressOf" => {
                let (p, V::MutRef(t)) = self.emit_expr(&args[0])? else {
                    return Err("可変参照が必要です".into());
                };
                Ok((
                    p,
                    V::Ptr(match *t {
                        V::Array { element, .. } => Box::new(element.ty()),
                        _ => t,
                    }),
                ))
            }
            cast if cast.starts_with("#ptrCast:") => {
                let dest = cast.strip_prefix("#ptrCast:").unwrap_or("void");
                let tr = naxus_syntax::ast::TypeRef {
                    name: "Ptr".into(),
                    type_args: vec![dest.into()],
                };
                let t = naxus_syntax::resolve_type_ref(self.di.ok_or("型情報がありません")?, &tr)
                    .map_err(|e| e.to_string())?;
                Ok((self.emit_expr(&args[0])?.0, t))
            }
            "#ptrAdd" => {
                let (p, V::Ptr(t)) = self.emit_expr(&args[0])? else {
                    return Err("Ptr が必要です".into());
                };
                let (i, _) = self.emit_expr(&args[1])?;
                let v = self.fresh_tmp();
                self.emit_line(format!(
                    "  {v} = getelementptr {}, ptr {p}, i64 {i}",
                    llvm_val_type(&t)
                ));
                Ok((v, V::Ptr(t)))
            }
            _ => Err("不明な参照操作".into()),
        }
    }
}

// A view lives in the caller's stack frame. Its fields have no drop glue.
impl FunctionEmitter<'_> {
    fn view_layout(&self, name: &str) -> Result<(String, Vec<V>), String> {
        let di = self.di.ok_or("view の型がありません")?;
        let fields = di.views[name]
            .fields
            .iter()
            .map(|f| naxus_syntax::view_field_type(di, f).map_err(|d| d.message))
            .collect::<Result<Vec<_>, _>>()?;
        let layout = format!(
            "{{ {} }}",
            fields
                .iter()
                .map(llvm_val_type)
                .collect::<Vec<_>>()
                .join(", ")
        );
        Ok((layout, fields))
    }
    fn view_slot(
        &mut self,
        p: &str,
        layout: &str,
        name: &str,
        field: &str,
    ) -> Result<(String, usize), String> {
        let i = self.di.ok_or("view の型がありません")?.views[name]
            .fields
            .iter()
            .position(|f| f.name == field)
            .ok_or("view フィールドがありません")?;
        let slot = self.fresh_tmp();
        self.emit_line(format!(
            "  {slot} = getelementptr inbounds {layout}, ptr {p}, i32 0, i32 {i}"
        ));
        Ok((slot, i))
    }
    pub(super) fn emit_view(
        &mut self,
        name: &str,
        fields: &[(String, Expr)],
    ) -> Result<(String, V), String> {
        let (layout, types) = self.view_layout(name)?;
        let p = self.fresh_tmp();
        self.body.alloca(format!("  {p} = alloca {layout}"));
        for (n, e) in fields {
            let (v, _) = self.emit_expr(e)?;
            let (slot, i) = self.view_slot(&p, &layout, name, n)?;
            self.emit_line(format!(
                "  store {} {v}, ptr {slot}",
                llvm_val_type(&types[i])
            ));
        }
        Ok((p, V::View(name.into())))
    }
    pub(super) fn view_field(
        &mut self,
        p: &str,
        name: &str,
        field: &str,
    ) -> Result<(String, V), String> {
        let (layout, types) = self.view_layout(name)?;
        let (slot, i) = self.view_slot(p, &layout, name, field)?;
        let v = self.fresh_tmp();
        self.emit_line(format!(
            "  {v} = load {}, ptr {slot}",
            llvm_val_type(&types[i])
        ));
        Ok((v, types[i].clone()))
    }
}
