//! Temporary values live through the full expression. A binding either adopts
//! the temporary or takes the previous binding's ownership on this path.
use super::{Expr, FunctionEmitter, ResolvedDi, ValType};
use std::fmt::Write;

#[cfg(test)]
#[path = "cleanup.test.rs"]
mod tests;

#[derive(Default, Clone)]
pub(super) struct Cleanup {
    locals: Vec<Owner>,
    temps: Vec<(String, ValType)>,
}

#[derive(Clone)]
struct Owner {
    name: String,
    slot: String,
    ty: ValType,
}

fn list_drop(element: &str, value: &str) -> String {
    let element = super::collection::storage_type(element);
    match element {
        "int" | "string" => format!("@naxus_list_{element}_free(ptr {value})"),
        "double" => format!("@naxus_list_f64_free(ptr {value})"),
        "boolean" => format!("@naxus_list_bool_free(ptr {value})"),
        _ => format!("@naxus_list_ptr_free(ptr {value}, ptr @naxus_drop_fields_{element})"),
    }
}

// Resolve the ownership plan's declaration path only after type layout.
fn field_indices(di: &ResolvedDi, root: &str, path: &[usize]) -> String {
    let mut result = String::new();
    let mut decl = &di.structs[root];
    for (depth, &i) in path.iter().enumerate() {
        let f = &decl.fields[i];
        let mut index = super::llvm_field_begin_index(decl, &f.name, di).expect("checked field");
        if f.nullable && !matches!(f.type_name.as_str(), "string" | "decimal") {
            index += 1
        }
        write!(result, ", i32 {index}").unwrap();
        if depth + 1 < path.len() {
            decl = &di.structs[&f.type_name]
        }
    }
    result
}

pub(super) fn emit_field_drops(out: &mut String, di: &ResolvedDi, name: &str, base: &str) {
    use naxus_syntax::ownership::Resource::*;
    for (slot, (path, resource)) in di.ownership.fields[name].iter().enumerate().rev() {
        let indices = field_indices(di, name, path);
        writeln!(
            out,
            "  %field.{slot} = getelementptr %{name}, ptr {base}, i32 0{indices}"
        )
        .unwrap();
        let val = format!("%value.{slot}");
        let action = match resource {
            NativeHandle(tag) => {
                let release = &di.native_releases[tag];
                writeln!(
                    out,
                    "  {val} = load ptr, ptr %field.{slot}, align 8
  %has.{slot} = icmp ne ptr {val}, null
  br i1 %has.{slot}, label %release.{slot}, label %next.{slot}
release.{slot}:
  call void @{release}(ptr {val})
  br label %next.{slot}
next.{slot}:"
                )
                .unwrap();
                continue;
            }
            Variant(ty) => {
                writeln!(out, "  call void @nx.variant.drop.{ty}(ptr %field.{slot})").unwrap();
                continue;
            }
            String => format!("@naxus_string_free(ptr {val})"),
            Map(_) => format!("@naxus_map_free(ptr {val})"),
            List(ty) => list_drop(ty, &val),
            Object(nested) => format!("@naxus_drop_object_{nested}(ptr {val})"),
        };
        writeln!(
            out,
            "  {val} = load ptr, ptr %field.{slot}, align 8\n  call void {action}"
        )
        .unwrap();
    }
}

pub(super) fn list_suffix(ty: &str) -> &str {
    match super::collection::storage_type(ty) {
        name @ ("int" | "string") => name,
        "double" => "f64",
        "boolean" => "bool",
        _ => "ptr",
    }
}

fn emit_copy(out: &mut String, di: &ResolvedDi, name: &str) {
    use naxus_syntax::ownership::Resource;
    writeln!(
        out,
        "define internal void @nx.copy.{name}(ptr %dst, ptr %src) {{"
    )
    .unwrap();
    // Loading an inline array as an aggregate can expand a single 4 KiB
    // copy into thousands of scalar loads/stores. Keep it a block copy.
    if super::use_block_copy(name, di) {
        writeln!(
            out,
            r#"  %end = getelementptr %{name}, ptr null, i32 1
  %size = ptrtoint ptr %end to i64
  call void @llvm.memcpy.p0.p0.i64(ptr %dst, ptr %src, i64 %size, i1 false)"#
        )
        .unwrap();
    } else {
        writeln!(
            out,
            r#"  %value = load %{name}, ptr %src, align 1
  store %{name} %value, ptr %dst, align 1"#
        )
        .unwrap();
    }
    for (slot, (path, r)) in di.ownership.fields[name].iter().enumerate() {
        let indices = field_indices(di, name, path);
        let clone = match r {
            Resource::Variant(ty) => {
                writeln!(out,"  %field{slot} = getelementptr %{name}, ptr %dst, i32 0{indices}\n  call void @nx.variant.clone.{ty}(ptr %field{slot})").unwrap();
                continue;
            }
            Resource::String => format!("@naxus_string_dup(ptr %old{slot})"),
            Resource::Map(ty) | Resource::List(ty) => {
                let callback = if di.structs.contains_key(ty) {
                    format!("@nx.clone.{ty}")
                } else {
                    "null".into()
                };
                let kind = if matches!(r, Resource::Map(_)) {
                    "map".into()
                } else {
                    format!("list_{}", list_suffix(ty))
                };
                format!("@naxus_{kind}_clone(ptr %old{slot}, ptr {callback})")
            }
            Resource::NativeHandle(_) | Resource::Object(_) => {
                unreachable!("objects cannot be stored in value types")
            }
        };
        writeln!(
            out,
            r#"  %field{slot} = getelementptr %{name}, ptr %dst, i32 0{indices}
  %old{slot} = load ptr, ptr %field{slot}, align 1
  %new{slot} = call ptr {clone}
  store ptr %new{slot}, ptr %field{slot}, align 1"#
        )
        .unwrap();
    }
    let alloc = super::allocate_value(di, name, "%size");
    writeln!(
        out,
        r#"  ret void
}}
define internal ptr @nx.clone.{name}(ptr %src) {{
  %end = getelementptr %{name}, ptr null, i32 1
  %size = ptrtoint ptr %end to i64
  %dst = call ptr {alloc}
  call void @nx.copy.{name}(ptr %dst, ptr %src)
  ret ptr %dst
}}"#
    )
    .unwrap();
}

pub(super) fn declare_clones(out: &mut String) {
    for kind in [
        "map",
        "list_int",
        "list_string",
        "list_bool",
        "list_f64",
        "list_ptr",
    ] {
        writeln!(out, "declare ptr @naxus_{kind}_clone(ptr, ptr)").unwrap();
    }
}
pub(super) fn emit_drop_functions(out: &mut String, di: &ResolvedDi) {
    let mut names: Vec<_> = di.structs.keys().collect();
    names.sort();
    for name in names {
        // Object layouts are released together with their heap block.
        if !di.structs[name].type_params.is_empty() || name.starts_with("obj.") {
            continue;
        }
        let st = &di.structs[name];
        if st.is_enum() && !st.tag_only() {
            super::enums::emit_helpers(out, di, st);
        }
        emit_copy(out, di, name);
        writeln!(
            out,
            "define internal void @naxus_drop_fields_{name}(ptr %row) {{"
        )
        .unwrap();
        out.push_str("entry:\n  %empty = icmp eq ptr %row, null\n  br i1 %empty, label %done, label %drop\ndrop:\n");
        emit_field_drops(out, di, name, "%row");
        out.push_str("  br label %done\ndone:\n  ret void\n}\n\n");
    }
}

impl FunctionEmitter<'_> {
    pub(super) fn emit_branch_value(&mut self, expr: &Expr) -> Result<(String, ValType), String> {
        let (mut value, ty) = self.emit_expr(expr)?;
        match ty {
            ValType::String | ValType::Decimal => value = self.owned_string(&value),
            ValType::ListInstance { .. } | ValType::MapInstance { .. } | ValType::Object(_) => {
                if !self.take_temp(&value) {
                    return Err("三項演算子では借用中の値を所有値にできません".into());
                }
            }
            _ => {}
        }
        Ok((value, ty))
    }

    pub(super) fn branch_temps(&mut self, mark: usize) -> Vec<(String, ValType)> {
        self.cleanup.temps.split_off(mark)
    }

    // An earlier argument can still borrow a string replaced in one branch.
    // Keep those temporaries until the end of the entire expression. All drop
    // functions accept null on paths where the temporary was never created.
    pub(super) fn merge_temps(
        &mut self,
        temps: Vec<(String, ValType)>,
        taken: &str,
        skipped: &str,
    ) {
        for (value, ty) in temps {
            let ptr = self.fresh_tmp();
            self.emit_line(format!(
                "  {ptr} = phi ptr [ {value}, %{taken} ], [ null, %{skipped} ]"
            ));
            self.cleanup.temps.push((ptr, ty));
        }
    }

    pub(super) fn bind_aggregate(&mut self, name: &str, expr: &Expr, value: &str, ty: &ValType) {
        if naxus_syntax::ownership::binding(expr, ty) == naxus_syntax::ownership::Action::Borrow {
            // A field binding borrows. Extend temporary storage backing the
            // view to the end of this block. An index is an owned copy.
            let mut i = 0;
            while i < self.cleanup.temps.len() {
                if matches!(self.cleanup.temps[i].1, ValType::String | ValType::Decimal) {
                    i += 1;
                } else {
                    let (parent, parent_ty) = self.cleanup.temps.remove(i);
                    self.track_owner(name, &parent, parent_ty);
                }
            }
            return;
        }
        if !self.give_away(expr, value) {
            return; // trivial value
        }
        // An object in a region owns its fields, while the region owns the block.
        if let (
            Expr::New {
                region: Some(_), ..
            },
            ValType::Object(class),
        ) = (expr, ty)
        {
            self.track_owner(
                name,
                value,
                ValType::Struct(super::object::layout_name(class)),
            );
        } else {
            self.track_owner(name, value, ty.clone());
        }
    }

    /// Transfer the value to a new owner: adopt a temporary or clear the
    /// previous local on the executed path. Other branches keep their owner.
    pub(super) fn give_away(&mut self, expr: &Expr, value: &str) -> bool {
        if self.take_temp(value) {
            return true;
        }
        let Expr::Variable { name, .. } = expr else {
            return false;
        };
        let Some(previous) = self.cleanup.locals.iter().rev().find(|o| o.name == *name) else {
            return false;
        };
        self.emit_line(format!("  store ptr null, ptr {}, align 8", previous.slot));
        true
    }

    pub(super) fn move_into_field(
        &mut self,
        parent: &str,
        base: &str,
        offset: u32,
        src: &str,
        nested: &str,
    ) {
        let to = self.struct_field_gep(parent, base, offset);
        let bytes = self.di.unwrap().layouts[nested].size;
        self.emit_line(format!(
            "  call void @llvm.memcpy.p0.p0.i64(ptr {to}, ptr {src}, i64 {bytes}, i1 false)"
        ));
    }

    pub(super) fn own_temp(&mut self, value: &str, ty: &ValType) {
        if let ValType::Struct(name) = ty {
            if !self.di.expect("checked struct").ownership.needs_drop(name) {
                return;
            }
        }
        self.cleanup.temps.push((value.to_owned(), ty.clone()));
    }

    pub(super) fn owns_temp(&self, value: &str) -> bool {
        self.cleanup.temps.iter().any(|(p, _)| p == value)
    }

    pub(super) fn take_temp(&mut self, value: &str) -> bool {
        if let Some(i) = self.cleanup.temps.iter().rposition(|(ptr, _)| ptr == value) {
            self.cleanup.temps.remove(i);
            return true;
        }
        false
    }

    pub(super) fn track_owner(&mut self, name: &str, value: &str, ty: ValType) {
        let slot = self.fresh_tmp();
        self.body.alloca(format!("  {slot} = alloca ptr, align 8"));
        self.emit_line(format!("  store ptr {value}, ptr {slot}, align 8"));
        self.cleanup.locals.push(Owner {
            name: name.into(),
            slot,
            ty,
        });
    }

    pub(super) fn own_string_slot(&mut self, name: &str, slot: &str) {
        self.cleanup.locals.push(Owner {
            name: name.into(),
            slot: slot.into(),
            ty: ValType::String,
        });
    }

    pub(super) fn emit_drop(&mut self, value: &str, ty: &ValType) {
        let call = match ty {
            ValType::ClassInstance(tag) if tag.starts_with("#thread:") => match tag.as_str() {
                "#thread:scope" => {
                    format!("@naxus_threads_leave(ptr {value}, ptr %nx.state, ptr @nx.drop.error)")
                }
                "#thread:pool" => format!("@naxus_threads_pool_free(ptr {value})"),
                "#thread:mutex" => format!("@naxus_threads_unlock_free(ptr {value})"),
                "#thread:channel" => format!("@naxus_threads_channel_free(ptr {value})"),
                _ => unreachable!(),
            },
            ValType::PgConnectionInstance => {
                self.emit_line(format!(
                    "  call double @LegacyPg_close(ptr {value}, ptr %nx.state)"
                ));
                return;
            }
            ValType::NativeHandle(tag) => {
                let release = &self.di.unwrap().native_releases[tag];
                let has = self.fresh_tmp();
                let drop = self.fresh_label("c.release");
                let next = self.fresh_label("c.done");
                self.emit_line(format!("  {has} = icmp ne ptr {value}, null"));
                self.emit_line(format!("  br i1 {has}, label %{drop}, label %{next}"));
                self.start_block(drop);
                self.emit_line(format!("  call void @{release}(ptr {value})"));
                self.emit_line(format!("  br label %{next}"));
                self.start_block(next);
                return;
            }
            ValType::Struct(name) => format!("@naxus_drop_fields_{name}(ptr {value})"),
            ValType::Nullable(inner) => match inner.as_ref() {
                ValType::String | ValType::Decimal => format!("@naxus_string_free(ptr {value})"),
                ValType::Struct(name) => format!("@naxus_drop_fields_{name}(ptr {value})"),
                _ => return,
            },
            ValType::Object(name) => format!("@naxus_drop_object_{name}(ptr {value})"),
            ValType::ListInstance { element_type, .. } => list_drop(element_type, value),
            ValType::MapInstance { .. } => format!("@naxus_map_free(ptr {value})"),
            ValType::String | ValType::Decimal => format!("@naxus_string_free(ptr {value})"),
            _ => unreachable!("not an owned resource"),
        };
        self.emit_line(format!("  call void {call}"));
    }

    pub(super) fn temp_mark(&self) -> usize {
        self.cleanup.temps.len()
    }

    pub(super) fn finish_temps(&mut self, mark: usize) {
        while self.cleanup.temps.len() > mark {
            let (ptr, ty) = self.cleanup.temps.pop().unwrap();
            self.emit_drop(&ptr, &ty);
        }
    }

    pub(super) fn local_mark(&self) -> usize {
        self.cleanup.locals.len()
    }

    // A later sibling can own a value before an earlier task resumes and fails.
    // The normal lexical unwind only knows about bindings emitted so far.
    pub(super) fn finish_group(&mut self) -> Result<(), String> {
        let plan = self.flow.pop_group()?;
        let prelude = self.body.instructions(plan.prelude);
        let branch = prelude.pop().ok_or("missing task dispatch")?;
        for owner in &self.cleanup.locals[plan.first..] {
            if matches!(
                owner.ty,
                ValType::NativeHandle(_)
                    | ValType::PgConnectionInstance
                    | ValType::ClassInstance(_)
            ) {
                return Err("Task で外部資源を保持できません".into());
            }
            prelude.push(format!("  store ptr null, ptr {}, align 8", owner.slot));
        }
        prelude.push(branch);
        let saved = self.body.current();
        for failure in plan.failures.into_iter().rev() {
            let (block, pos) = (failure.block, failure.position);
            let mark = failure.mark.ok_or("missing task cleanup boundary")?;
            if let Some(parent) = &mut self.flow.group {
                // This failure also needs the drops for later outer siblings.
                parent.defer_failure(block, pos);
            }
            self.body.select(block);
            let tail = self.body.instructions(block).split_off(pos);
            self.emit_drops(mark);
            self.body.instructions(block).extend(tail);
        }
        self.body.select(saved);
        Ok(())
    }

    pub(super) fn emit_drops(&mut self, mark: usize) {
        for i in (mark..self.cleanup.locals.len()).rev() {
            let ptr = self.fresh_tmp();
            let owner = &self.cleanup.locals[i];
            let ty = owner.ty.clone();
            self.emit_line(format!("  {ptr} = load ptr, ptr {}, align 8", owner.slot));
            self.emit_drop(&ptr, &ty);
        }
    }

    pub(super) fn leave_block(&mut self, mark: usize) {
        if !self.returned {
            self.emit_drops(mark);
        }
        self.cleanup.locals.truncate(mark);
    }

    /// Return strings with an owned ABI. This includes a field borrowed from
    /// a temporary row: the row may be destroyed before the caller runs.
    pub(super) fn owned_string(&mut self, value: &str) -> String {
        if self.take_temp(value) {
            return value.into();
        }
        let result = self.fresh_tmp();
        self.emit_line(format!(
            "  {result} = call ptr @naxus_string_dup(ptr {value})"
        ));
        result
    }
}
