//! Runtime objects: a heap block laid out like a struct, a generated drop
//! function, and methods that take the block as `%this`.
use super::{
    Expr, FunctionEmitter, ResolvedDi, ValType, emit_class_method, llvm_field_begin_index,
    llvm_slots_for_field, llvm_val_type, method_symbol,
};
use naxus_syntax::ast::{MethodDecl, StructDecl};
use naxus_syntax::{
    method_decl_return_type, object_field_type, object_layout_fields, returns_receiver,
    runtime_object,
};
use std::fmt::Write;

#[cfg(test)]
#[path = "object.test.rs"]
mod tests;

/// Source identifiers cannot contain `.`, so this never names a user struct.
pub(super) fn layout_name(object: &str) -> String {
    format!("obj.{object}")
}

pub(super) fn with_object_layouts(di: &ResolvedDi) -> std::borrow::Cow<'_, ResolvedDi> {
    let mut layouts = std::borrow::Cow::Borrowed(di);
    for class in object_decls(di) {
        let out = layouts.to_mut();
        let name = layout_name(&class.name);
        out.structs.insert(
            name.clone(),
            StructDecl {
                is_view: false,
                variants: Vec::new(),
                application: None,
                decorators: Vec::new(),
                name: name.clone(),
                type_params: Vec::new(),
                fields: object_layout_fields(class),
            },
        );
        out.ownership.layout(&name, &out.structs, &out.classes);
    }
    layouts
}

fn object_decls(di: &ResolvedDi) -> Vec<&naxus_syntax::ast::ClassDecl> {
    let mut objects: Vec<_> = di
        .classes
        .values()
        .filter(|c| runtime_object(di, &c.name).is_some())
        .collect();
    objects.sort_by(|a, b| a.name.cmp(&b.name));
    objects
}

pub(super) fn emit_object_drops(out: &mut String, di: &ResolvedDi) {
    for class in object_decls(di) {
        let layout = layout_name(&class.name);
        if di.decorator_artifacts.regions {
            writeln!(
                out,
                "define internal void @naxus_drop_fields_{layout}(ptr %obj) {{\nentry:"
            )
            .unwrap();
            super::cleanup::emit_field_drops(out, di, &layout, "%obj");
            out.push_str("  ret void\n}\n");
        }

        writeln!(
            out,
            "define internal void @naxus_drop_object_{}(ptr %obj) {{",
            class.name
        )
        .unwrap();
        out.push_str("entry:\n  %empty = icmp eq ptr %obj, null\n  br i1 %empty, label %done, label %drop\ndrop:\n");
        super::cleanup::emit_field_drops(out, di, &layout, "%obj");
        out.push_str("  call void @free(ptr %obj)\n  br label %done\ndone:\n  ret void\n}\n\n");
    }
}

pub(super) fn emit_object_methods(
    out: &mut String,
    di: &ResolvedDi,
    string_literals: &mut Vec<String>,
    checked: &super::CheckedProgram,
) -> Result<(), String> {
    for class in object_decls(di) {
        for method in &class.methods {
            out.push_str(&emit_class_method(
                di,
                class,
                method,
                string_literals,
                Some(checked),
            )?);
            out.push('\n');
        }
    }
    Ok(())
}

impl FunctionEmitter<'_> {
    pub(super) fn current_object(&self) -> Option<String> {
        let class = &self.method_ctx.as_ref()?.class_name;
        runtime_object(self.di?, class).map(|c| c.name.clone())
    }

    fn object_field_slot(&self, field: &str) -> Result<(String, u32, ValType), String> {
        let di = self.di.expect("object method");
        let owner = self.current_object().expect("object method");
        let layout = layout_name(&owner);
        let index = llvm_field_begin_index(&di.structs[&layout], field, di)?;
        let ty = object_field_type(di, &di.classes[&owner], field).map_err(|d| d.to_string())?;
        Ok((layout, index, ty))
    }

    /// Strings may be replaced by a later `this.f = …`, so reads are copies.
    /// Other owned fields are fixed by `new` and can be borrowed.
    pub(super) fn emit_object_field(&mut self, field: &str) -> Result<(String, ValType), String> {
        let (layout, index, ty) = self.object_field_slot(field)?;
        let gep = self.struct_field_gep(&layout, "%this", index);
        let value = self.load_local(&gep, &ty);
        if matches!(ty, ValType::String | ValType::Decimal) {
            let copy = self.fresh_tmp();
            self.emit_line(format!(
                "  {copy} = call ptr @naxus_string_dup(ptr {value})"
            ));
            self.own_temp(&copy, &ty);
            return Ok((copy, ty));
        }
        Ok((value, ty))
    }

    pub(super) fn emit_object_set_field(
        &mut self,
        field: &str,
        value: &Expr,
    ) -> Result<(), String> {
        let (layout, index, ty) = self.object_field_slot(field)?;
        let (v, _) = self.emit_expr(value)?;
        let gep = self.struct_field_gep(&layout, "%this", index);
        match ty {
            ValType::Double => self.emit_line(format!("  store double {v}, ptr {gep}, align 8")),
            ValType::Number(n) => self.emit_line(format!(
                "  store {} {v}, ptr {gep}",
                super::numeric::llvm(n)
            )),
            ValType::Int => self.emit_line(format!("  store i64 {v}, ptr {gep}, align 8")),
            ValType::Bool => self.emit_line(format!("  store i8 {v}, ptr {gep}, align 1")),
            ValType::String | ValType::Decimal => {
                let old = self.fresh_tmp();
                self.emit_line(format!("  {old} = load ptr, ptr {gep}, align 8"));
                let new = self.owned_string(&v);
                self.emit_line(format!("  store ptr {new}, ptr {gep}, align 8"));
                self.emit_line(format!("  call void @naxus_string_free(ptr {old})"));
            }
            _ => return Err(format!("this.{field} は new の後に置き換えられません")),
        }
        Ok(())
    }

    pub(super) fn emit_new_object(
        &mut self,
        name: &str,
        fields: &[(String, Expr)],
        region: Option<String>,
    ) -> Result<(String, ValType), String> {
        let di = self.di.expect("checked object");
        let class = di.classes[name].clone();
        let layout = layout_name(name);
        let decl = di.structs[&layout].clone();
        let end = self.fresh_tmp();
        let size = self.fresh_tmp();
        let ptr = self.fresh_tmp();

        self.emit_line(format!(
            "  {end} = getelementptr %{layout}, ptr null, i32 1"
        ));
        self.emit_line(format!("  {size} = ptrtoint ptr {end} to i64"));
        // malloc(0) may legitimately return null for an object without fields.
        let bytes = if decl.fields.is_empty() {
            "1".to_string()
        } else {
            size
        };
        let alloc = if let Some(arena) = &region {
            let align = decl
                .fields
                .iter()
                .filter_map(|f| di.layouts.get(&f.type_name).map(|l| l.align))
                .max()
                .unwrap_or(8)
                .max(8);
            format!("@naxus_region_alloc(ptr {arena}, i64 {bytes}, i64 {align})")
        } else {
            super::allocate_value(di, &layout, &bytes)
        };
        self.emit_line(format!("  {ptr} = call ptr {alloc}"));
        self.require_allocation(&ptr)?;
        self.zero_struct(&layout, &ptr);
        let ty = ValType::Object(name.to_owned());
        if region.is_some() {
            self.own_temp(&ptr, &ValType::Struct(layout.clone()));
        } else {
            self.own_temp(&ptr, &ty);
        }
        let mut slot = 0u32;
        for f in &decl.fields {
            let start = slot;
            slot += llvm_slots_for_field(f, di).len() as u32;
            let (_, expr) = fields
                .iter()
                .find(|(n, _)| *n == f.name)
                .ok_or_else(|| format!("new {name}: フィールド {} がありません", f.name))?;
            let ty = object_field_type(di, &class, &f.name).map_err(|d| d.to_string())?;
            let (v, vt) = self.emit_expr(expr)?;
            match ty {
                ValType::Object(_) | ValType::ListInstance { .. } | ValType::MapInstance { .. } => {
                    self.give_away(expr, &v);
                    let gep = self.struct_field_gep(&layout, &ptr, start);
                    self.emit_line(format!("  store ptr {v}, ptr {gep}, align 8"));
                }
                ValType::NativeHandle(_) | ValType::ClassInstance(_) => {
                    if matches!(ty, ValType::NativeHandle(_)) {
                        self.take_temp(&v);
                    }
                    let gep = self.struct_field_gep(&layout, &ptr, start);
                    self.emit_line(format!("  store ptr {v}, ptr {gep}, align 8"));
                }
                _ => self.store_struct_field_value(&layout, &ptr, start, f, &v, &vt)?,
            }
        }

        Ok((ptr, ty))
    }

    /// A call on a DI class or object instance. A chain method yields its
    /// receiver unchanged; any other object result is a new owned value.
    pub(super) fn emit_instance_call(
        &mut self,
        recv_ptr: String,
        recv_class: String,
        method: &str,
        args: &[Expr],
    ) -> Result<(String, ValType), String> {
        let di = self
            .di
            .ok_or_else(|| "内部エラー: DI がありません".to_string())?;
        let class = di
            .classes
            .get(&recv_class)
            .ok_or_else(|| format!("クラスが見つかりません: {recv_class}"))?;
        let values = args
            .iter()
            .map(|arg| self.emit_expr(arg))
            .collect::<Result<Vec<_>, _>>()?;
        let types = values.iter().map(|(_, ty)| ty.clone()).collect::<Vec<_>>();
        // Use the current backend declaration: folding may have changed
        // its body since checking. Never rely on a source span or ordinal.
        let resolved = self
            .calls
            .and_then(|c| c.lookup(&recv_class, method, &types))
            .and_then(|key| class.methods.iter().find(|m| m.name == key));
        let m: &MethodDecl = match resolved {
            Some(m) => m,
            None => {
                naxus_syntax::select_method(di, class, method, &types).map_err(|d| d.to_string())?
            }
        };
        let method = m.name.as_str();
        let chain = returns_receiver(class, m);
        let ret_ty = method_decl_return_type(di, class, m).map_err(|d| d.to_string())?;
        let mut arg_vals = vec![format!("ptr {recv_ptr}")];
        let destination = if let ValType::Array { element, len } = ret_ty {
            let out = self.array_destination(element, len);
            arg_vals.push(format!("ptr {out}"));
            Some(out)
        } else if let ValType::Struct(name) = &ret_ty {
            let out = self.struct_destination(name);
            arg_vals.push(format!("ptr {out}"));
            Some(out)
        } else {
            None
        };
        for ((v, got), p) in values.into_iter().zip(&m.params) {
            match got {
                ValType::View(_) | ValType::Ref(_) | ValType::MutRef(_) | ValType::Ptr(_) => {
                    arg_vals.push(format!("ptr {v}"))
                }
                ValType::Double => arg_vals.push(format!("double {v}")),
                ValType::Array { .. }
                | ValType::Slice(_)
                | ValType::Tag(_)
                | ValType::Int
                | ValType::Number(_) => arg_vals.push(format!("{} {v}", llvm_val_type(&got))),
                ValType::Bool => arg_vals.push(format!("i8 {v}")),
                ValType::Struct(_)
                | ValType::Object(_)
                | ValType::Decimal
                | ValType::String
                | ValType::Error
                | ValType::Native
                | ValType::CStr
                | ValType::CBytes
                | ValType::CStrArray
                | ValType::NativeHandle(_)
                | ValType::ClassInstance(_)
                | ValType::MapInstance { .. }
                | ValType::ListInstance { .. }
                | ValType::PgConnectionInstance => arg_vals.push(format!("ptr {v}")),
                ValType::Nullable(_) => {
                    return Err("nullable をメソッド引数に渡せません（MVP）".to_string());
                }
                ValType::AnonStruct(_) | ValType::Void => {
                    return Err(format!("引数 `{}` の型が合いません（codegen）", p.name));
                }
            }
        }
        let symbol = if self.routing {
            super::entry::symbol(di, &recv_class, method)
        } else {
            method_symbol(&recv_class, method)
        };
        if super::entry::enabled(di) && recv_class != "Map" {
            arg_vals.push("ptr %nx.state".into());
        }
        if matches!(ret_ty, ValType::Void) {
            self.emit_line(format!("  call void @{symbol}({})", arg_vals.join(", ")));
            self.guard()?;
            return Ok(("0".to_string(), ValType::Void));
        }
        let tmp = self.fresh_tmp();
        self.emit_line(format!(
            "  {tmp} = call {} @{symbol}({})",
            llvm_val_type(&ret_ty),
            arg_vals.join(", ")
        ));
        self.guard()?;
        if chain {
            return Ok((recv_ptr, ret_ty));
        }
        if matches!(ret_ty, ValType::Object(_)) {
            self.own_temp(&tmp, &ret_ty);
        }
        if let Some(out) = destination {
            return Ok((out, ret_ty));
        }
        Ok((tmp, ret_ty))
    }
}
