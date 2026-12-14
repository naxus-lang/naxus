//! Enum tags start at one. A zeroed aggregate has no active payload, including
//! when a nested initializer throws. Only the active payload owns resources.
use super::{Expr, FnEmit, LayoutSlot, ResolvedDi, StructDecl, ValType, llvm_slots_for_type_name};
use naxus_syntax::{Numeric, ast::MatchArm};
use std::fmt::Write;

// All current flattened slots have alignment <= 8. Arrays are inline.
fn payload_words(name: &str, di: &ResolvedDi) -> usize {
    let mut size = 0usize;
    for slot in llvm_slots_for_type_name(name, di) {
        let (count, item) = match slot {
            LayoutSlot::Scalar(ty) => (1, ty),
            LayoutSlot::Array(ty, n) => (n, ty),
        };
        let width = match item {
            "i8" => 1,
            "i16" => 2,
            "i32" | "float" => 4,
            "ptr" | "i64" | "double" => 8,
            _ => unreachable!("invalid enum slot {item}"),
        };
        size = size.next_multiple_of(width) + count * width;
    }
    size.div_ceil(8).max(1)
}

pub(super) fn layout(decl: &StructDecl, di: &ResolvedDi) -> Vec<LayoutSlot> {
    let mut slots = vec![LayoutSlot::Scalar("i64")];
    if let Some(words) = decl
        .variants
        .iter()
        .filter_map(|v| v.payload.as_deref())
        .map(|ty| payload_words(ty, di))
        .max()
    {
        slots.push(LayoutSlot::Array("i64", words));
    }
    slots
}

// Clone runs on an already bit-copied destination. Replace just its owning
// pointers, leaving the source untouched. Drop runs on the same tagged layout.
pub(super) fn emit_helpers(out: &mut String, di: &ResolvedDi, decl: &StructDecl) {
    let name = &decl.name;
    for op in ["clone", "drop"] {
        writeln!(
            out,
            "define internal void @nx.variant.{op}.{name}(ptr %base) {{
entry:
  %tag = load i64, ptr %base
  %data = getelementptr %{name}, ptr %base, i32 0, i32 1
  switch i64 %tag, label %done ["
        )
        .unwrap();
        let mut cases = String::new();
        for (index, v) in decl.variants.iter().enumerate() {
            let Some(ty) = v.payload.as_deref() else {
                continue;
            };
            let tag = index + 1;
            let string = matches!(ty, "string" | "decimal");
            if !string && !di.ownership.needs_drop(ty) {
                continue;
            }
            writeln!(out, "    i64 {tag}, label %case.{tag}").unwrap();
            writeln!(cases, "case.{tag}:").unwrap();
            if string {
                writeln!(cases, "  %old{tag} = load ptr, ptr %data").unwrap();
                if op == "clone" {
                    writeln!(cases,"  %new{tag} = call ptr @naxus_string_dup(ptr %old{tag})\n  store ptr %new{tag}, ptr %data").unwrap();
                } else {
                    writeln!(cases, "  call void @naxus_string_free(ptr %old{tag})").unwrap();
                }
            } else if op == "clone" {
                writeln!(cases, "  call void @nx.copy.{ty}(ptr %data, ptr %data)").unwrap();
            } else {
                writeln!(cases, "  call void @naxus_drop_fields_{ty}(ptr %data)").unwrap();
            }
            cases.push_str("  br label %done\n");
        }
        writeln!(out, "  ]\n{cases}done:\n  ret void\n}}").unwrap();
    }
}

impl FnEmit<'_> {
    pub(super) fn emit_variant(
        &mut self,
        name: &str,
        variant: &str,
        args: Option<&[Expr]>,
    ) -> Result<(String, ValType), String> {
        let decl = &self.di.expect("enum type").structs[name];
        let tag = decl
            .variants
            .iter()
            .position(|v| v.name == variant)
            .expect("checked variant")
            + 1;
        if decl.tag_only() {
            return Ok((tag.to_string(), ValType::Tag(name.into())));
        }
        let dst = self.struct_destination(name);
        self.emit_line(format!("  store %{name} zeroinitializer, ptr {dst}"));
        let ty = ValType::Struct(name.into());
        self.own_temp(&dst, &ty);
        if let Some([arg]) = args {
            let (value, kind) = self.emit_expr(arg)?;
            let data = self.struct_field_gep(name, &dst, 1);
            match &kind {
                ValType::Struct(inner) if self.take_temp(&value) => {
                    let data_value = self.fresh_tmp();
                    self.emit_line(format!("  {data_value} = load %{inner}, ptr {value}"));
                    self.emit_line(format!("  store %{inner} {data_value}, ptr {data}"));
                }
                ValType::String | ValType::Decimal => {
                    let owned = self.owned_string(&value);
                    self.emit_line(format!("  store ptr {owned}, ptr {data}"));
                }
                _ => self.store_val(&data, kind, &value)?,
            }
        }
        self.emit_line(format!("  store i64 {tag}, ptr {dst}"));
        Ok((dst, ty))
    }

    pub(super) fn emit_match(&mut self, subject: &Expr, arms: &[MatchArm]) -> Result<(), String> {
        let owners = self.local_mark();
        let temps = self.temp_mark();
        let (value, ty) = self.emit_expr(subject)?;
        // A subject may borrow a temporary parent. Keep it alive across all
        // arm statements, including nested branches with an early return.
        for (ptr, t) in self.branch_temps(temps) {
            self.track_owner(".match", &ptr, t);
        }
        let (name, tag) = match ty {
            ValType::Tag(n) => (n, value.clone()),
            ValType::Struct(n) => {
                let tag = self.fresh_tmp();
                self.emit_line(format!("  {tag} = load i64, ptr {value}"));
                (n, tag)
            }
            _ => return Err("match の対象は enum にしてください".into()),
        };
        let decl = &self.di.unwrap().structs[&name];
        let done = self.fresh_label("match.end");
        let invalid = self.fresh_label("match.invalid");
        let mut dispatch = format!("  switch i64 {tag}, label %{invalid} [");
        let mut cases = Vec::new();
        for arm in arms {
            let i = decl
                .variants
                .iter()
                .position(|v| v.name == arm.variant)
                .expect("checked arm");
            let label = self.fresh_label("match.case");
            write!(dispatch, "\n    i64 {}, label %{label}", i + 1).unwrap();
            cases.push((label, arm, &decl.variants[i]));
        }
        dispatch.push_str("\n  ]");
        self.emit_line(dispatch);
        self.start_block(invalid);
        self.emit_line("  unreachable".into());
        let mut continues = false;
        for (label, arm, variant) in cases {
            self.start_block(label);
            self.returned = false;
            if let (Some(binding), Some(t)) = (&arm.binding, &variant.payload)
                && binding != "_"
            {
                let data = self.struct_field_gep(&name, &value, 1);
                let kind = if let Some(n) = Numeric::named(t) {
                    n.ty()
                } else {
                    match t.as_str() {
                        "string" => ValType::String,
                        "decimal" => ValType::Decimal,
                        "boolean" => ValType::Bool,
                        _ => ValType::Struct(t.clone()),
                    }
                };
                self.local_allocas.insert(binding.clone(), (data, kind));
            }
            self.emit_block(&arm.body, false)?;
            if let Some(binding) = &arm.binding
                && binding != "_"
            {
                self.local_allocas.remove(binding);
            }
            if !self.returned {
                continues = true;
                self.emit_line(format!("  br label %{done}"));
            }
        }
        self.returned = !continues;
        if continues {
            self.start_block(done);
        }
        self.leave_block(owners);
        Ok(())
    }
}
