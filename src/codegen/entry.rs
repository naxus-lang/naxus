//! Entry hooks map errors to CLI/HTTP results. Ordinary DI method hooks
//! recover at the immediate call site, sharing the caller's error state.
use super::*;
use naxus_syntax::CallComposition;

pub(super) fn enabled(di: &ResolvedDi) -> bool {
    let a = &di.decorator_artifacts;
    a.regions
        || a.allocation_errors
        || !a.entries.is_empty()
        || !a.method_hooks.is_empty()
        || a.transaction.is_some()
        || !a.errors.is_empty()
}

pub(super) fn extra(di: &ResolvedDi) -> &'static str {
    if enabled(di) { ", ptr %nx.state" } else { "" }
}

pub(super) fn symbol(di: &ResolvedDi, class: &str, method: &str) -> String {
    let mut sym = method_symbol(class, method);
    if di
        .decorator_artifacts
        .entries
        .contains_key(&(class.into(), method.into()))
    {
        sym.push_str(".entry");
    }
    sym
}

pub(super) fn init_state(app: &str) -> String {
    format!(
        "  %nx.state = alloca %Naxus.State, align 8\n  store %Naxus.State zeroinitializer, ptr %nx.state\n  %nx.app = getelementptr %Naxus.State, ptr %nx.state, i32 0, i32 1\n  store ptr {app}, ptr %nx.app\n"
    )
}

impl FnEmit<'_> {
    pub(super) fn guard(&mut self) -> Result<(), String> {
        if self.in_hook || !self.di.is_some_and(enabled) {
            return Ok(());
        }
        let code = self.fresh_tmp();
        let ok = self.fresh_tmp();
        self.emit_line(format!("  {code} = load i32, ptr %nx.state"));
        self.emit_line(format!("  {ok} = icmp eq i32 {code}, 0"));
        self.branch_failure(ok, 0)
    }

    pub(super) fn require_status(&mut self, status: &str, code: i32) -> Result<(), String> {
        let ok = self.fresh_tmp();
        self.emit_line(format!("  {ok} = fcmp oeq double {status}, 0.0"));
        self.branch_failure(ok, code)
    }

    pub(super) fn require_allocation(&mut self, ptr: &str) -> Result<(), String> {
        let ok = self.fresh_tmp();
        self.emit_line(format!("  {ok} = icmp ne ptr {ptr}, null"));
        self.allocation_result(ok)
    }

    pub(super) fn allocation_result(&mut self, ok: String) -> Result<(), String> {
        if self.di.is_some_and(enabled) && !self.in_hook {
            return self.branch_failure(ok, 5);
        }
        let failed = self.fresh_label("oom");
        let next = self.fresh_label("allocated");
        self.emit_line(format!("  br i1 {ok}, label %{next}, label %{failed}"));
        self.start_block(failed);
        self.emit_line("  call void @llvm.trap()".into());
        self.emit_line("  unreachable".into());
        self.start_block(next);
        Ok(())
    }

    pub(super) fn branch_failure(&mut self, ok: String, code: i32) -> Result<(), String> {
        let failed = self.fresh_label("fail");
        let next = self.fresh_label("continue");
        self.emit_line(format!("  br i1 {ok}, label %{next}, label %{failed}"));
        self.start_block(failed);
        if code != 0 {
            self.emit_line(format!("  store i32 {code}, ptr %nx.state"));
        }
        self.unwind()?;
        self.start_block(next);
        Ok(())
    }

    pub(super) fn unwind(&mut self) -> Result<(), String> {
        // Keep the normal branch's ownership bookkeeping intact.
        let saved = self.cleanup.clone();
        self.finish_temps(0);
        if let Some((false, ptr, end)) = self.guard.clone() {
            let code = self.fresh_tmp();
            let wide = self.fresh_tmp();
            self.emit_line(format!("  {code} = load i32, ptr %nx.state"));
            self.emit_line(format!("  {wide} = sext i32 {code} to i64"));
            self.emit_line(format!("  store i64 {wide}, ptr {ptr}"));
            self.emit_line("  call void @nx.drop.error(ptr %nx.state)".into());
            self.emit_line("  store i32 0, ptr %nx.state".into());
            self.emit_line(format!("  br label %{end}"));
            self.cleanup = saved;
            return Ok(());
        }

        if let Some(frame) = self.group.as_ref().and_then(|g| g.dynamic.as_ref()) {
            if self.pool_storage().is_none() {
                self.emit_line(format!("  call void @free(ptr {})", frame.storage));
            }
        } else if let Some(plan) = &mut self.group {
            plan.failures.push((
                self.cur_block,
                self.blocks[self.cur_block].insts.len(),
                usize::MAX,
            ));
        }
        self.emit_drops(0);
        self.cleanup = saved;
        for i in (0..self.scopes.len()).rev() {
            self.close_scope(i);
        }
        if self.txn_active {
            self.end_transaction(false)?;
        }
        self.in_hook = true;
        if self.method_boundary {
            self.unwind_method()?;
            self.in_hook = false;
            return Ok(());
        }
        // Postpone the catch-all until every exact match at this scope has
        // been considered, even if it belongs to another provider.
        let mut fallback = None;
        for i in (0..self.active).rev() {
            let layer = &self.layers[i];
            for call in &layer.error {
                // Cleanup runs with a clear state so it can call other methods.
                let saved = self.fresh_tmp();
                self.emit_line(format!("  {saved} = load %Naxus.State, ptr %nx.state"));
                self.emit_line("  store i32 0, ptr %nx.state".into());
                self.emit_expr(call)?;
                self.emit_line("  call void @nx.drop.error(ptr %nx.state)".into());
                self.emit_line(format!("  store %Naxus.State {saved}, ptr %nx.state"));
            }
            for (hook, ty) in &layer.typed_errors {
                if ty == "Error" {
                    fallback = Some((&layer.provider, hook));
                } else {
                    self.convert_error(&layer.provider, hook, ty)?;
                }
            }
            if i == 0 || self.layers[i - 1].method_level != layer.method_level {
                if let Some((provider, hook)) = fallback.take() {
                    self.convert_error(provider, hook, "Error")?;
                }
            }
        }
        self.in_hook = false;
        if self.http_callback {
            let code = self.fresh_tmp();
            let handled = self.fresh_tmp();
            let done = self.fresh_label("handled");
            let fail = self.fresh_label("unhandled");
            self.emit_line(format!("  {code} = load i32, ptr %nx.state"));
            self.emit_line(format!("  {handled} = icmp eq i32 {code}, 4"));
            self.emit_line(format!("  br i1 {handled}, label %{done}, label %{fail}"));
            self.start_block(fail);
            self.emit_line("  call void @nx.drop.error(ptr %nx.state)".into());
            self.emit_line("  store %HttpResponse zeroinitializer, ptr %nx.out".into());
            self.emit_line("  store double 500.0, ptr %nx.out".into());
            self.emit_line(format!("  br label %{done}"));
            self.start_block(done);
            self.emit_line("  ret ptr %nx.out".into());
        } else {
            self.propagate();
        }
        Ok(())
    }

    /// Keep a single failure boundary regardless of the number of exits
    /// in the wrapped body. No lookup or indirect call at runtime.
    pub(super) fn wrap_method(&mut self, symbol: &str, args: &str) -> Result<(), String> {
        self.start_layers()?;
        let ty = self.return_type.clone();
        let llvm = llvm_val_type(&ty);
        let result = if ty == ValType::Void {
            ""
        } else {
            "%nx.value = "
        };
        self.emit_line(format!("  {result}call {llvm} @{symbol}.body({args})"));
        self.guard()?;
        // The body transferred ownership on success. An after() failure
        // must release that value before a handler can reuse %nx.out.
        if matches!(
            ty,
            ValType::String
                | ValType::Decimal
                | ValType::Struct(_)
                | ValType::Object(_)
                | ValType::ListInstance { .. }
                | ValType::MapInstance { .. }
        ) {
            self.own_temp("%nx.value", &ty);
        }
        self.end_layers()?;
        self.take_temp("%nx.value");
        if ty == ValType::Void {
            self.emit_line("  ret void".into());
        } else {
            self.emit_line(format!("  ret {llvm} %nx.value"));
        }
        Ok(())
    }

    fn propagate(&mut self) {
        if self.return_type == ValType::Void {
            self.emit_line("  ret void".into());
        } else {
            self.emit_line(format!(
                "  ret {} zeroinitializer",
                llvm_val_type(&self.return_type)
            ));
        }
    }

    fn unwind_method(&mut self) -> Result<(), String> {
        let layers = &self.layers[..self.active];
        let mut failed = None;
        for layer in layers.iter().rev() {
            for call in &layer.error {
                // Run all active cleanups. If one throws, keep its new error
                // for the caller and skip the mappers at this boundary.
                let saved = self.fresh_tmp();
                self.emit_line(format!("  {saved} = load %Naxus.State, ptr %nx.state"));
                self.emit_line("  store i32 0, ptr %nx.state".into());
                self.emit_expr(call)?;
                let code = self.fresh_tmp();
                let threw = self.fresh_tmp();
                self.emit_line(format!("  {code} = load i32, ptr %nx.state"));
                self.emit_line(format!("  {threw} = icmp ne i32 {code}, 0"));
                let replace = self.fresh_label("replace.error");
                let restore = self.fresh_label("restore.error");
                let done = self.fresh_label("cleanup.done");
                self.emit_line(format!(
                    "  br i1 {threw}, label %{replace}, label %{restore}"
                ));
                self.start_block(replace);
                self.release_previous(&saved);
                self.emit_line(format!("  br label %{done}"));
                self.start_block(restore);
                self.emit_line(format!("  store %Naxus.State {saved}, ptr %nx.state"));
                self.emit_line(format!("  br label %{done}"));
                self.start_block(done);
                failed = Some(if let Some(prev) = failed {
                    let either = self.fresh_tmp();
                    self.emit_line(format!("  {either} = or i1 {prev}, {threw}"));
                    either
                } else {
                    threw
                });
            }
        }
        if let Some(failed) = failed {
            let propagate = self.fresh_label("propagate");
            let recover = self.fresh_label("recover");
            self.emit_line(format!(
                "  br i1 {failed}, label %{propagate}, label %{recover}"
            ));
            self.start_block(propagate);
            self.propagate();
            self.start_block(recover);
        }
        for (owner, hook, ty) in CallComposition::recovery_order(layers) {
            self.convert_error(owner, hook, ty)?;
        }
        self.propagate();
        Ok(())
    }

    fn release_previous(&mut self, saved: &str) {
        let next = self.fresh_tmp();
        self.emit_line(format!("  {next} = load %Naxus.State, ptr %nx.state"));
        self.emit_line(format!("  store %Naxus.State {saved}, ptr %nx.state"));
        self.emit_line("  call void @nx.drop.error(ptr %nx.state)".into());
        self.emit_line(format!("  store %Naxus.State {next}, ptr %nx.state"));
    }

    fn hook(&mut self, call: &Expr, code: i32) -> Result<(), String> {
        self.in_hook = true;
        let (status, ty) = self.emit_expr(call)?;
        self.in_hook = false;
        self.guard()?;
        if ty == ValType::Double {
            self.require_status(&status, code)?;
        }
        Ok(())
    }

    pub(super) fn start_layers(&mut self) -> Result<(), String> {
        for (i, layer) in self.layers.iter().enumerate() {
            for call in &layer.before {
                self.hook(call, 1)?;
            }
            self.active = i + 1;
        }
        Ok(())
    }

    pub(super) fn end_layers(&mut self) -> Result<(), String> {
        let active = self.active;
        for i in (0..active).rev() {
            self.active = i + 1;
            for call in &self.layers[i].after {
                self.hook(call, 2)?;
            }
        }
        self.active = active;
        Ok(())
    }
}

// The app graph supplies immutable constructor edges. Rebind only the
// scoped portion on the callback stack, once per type and request. The
// suspended callback owns this stack until the last continuation returns.
fn request_instance(
    di: &ResolvedDi,
    emit: &mut FnEmit<'_>,
    name: &str,
    template: String,
    slots: &mut HashMap<String, String>,
) -> String {
    if let Some(slot) = slots.get(name) {
        return slot.clone();
    }
    let a = &di.decorator_artifacts;
    if !a.class_scopes.contains_key(name) && a.server.as_deref() != Some(name) {
        return template;
    }
    let c = &di.classes[name];
    let local = emit.fresh_tmp();
    let ty = type_name(name);
    emit.emit_line(format!("  {local} = alloca {ty}, align 8"));
    emit.emit_line(format!("  store {ty} zeroinitializer, ptr {local}"));
    slots.insert(name.to_owned(), local.clone());
    for (index, p) in c.ctor_params.iter().enumerate() {
        let i = index + c.instance_fields.len();
        let src = emit.fresh_tmp();
        let dep = emit.fresh_tmp();
        let dst = emit.fresh_tmp();
        emit.emit_line(format!(
            "  {src} = getelementptr {ty}, ptr {template}, i32 0, i32 {i}"
        ));
        emit.emit_line(format!("  {dep} = load ptr, ptr {src}"));
        let dep = request_instance(di, emit, &p.type_name, dep, slots);
        emit.emit_line(format!(
            "  {dst} = getelementptr {ty}, ptr {local}, i32 0, i32 {i}"
        ));
        emit.emit_line(format!("  store ptr {dep}, ptr {dst}"));
    }
    local
}

pub(super) fn callback(
    di: &ResolvedDi,
    handler: &str,
    literals: &mut Vec<String>,
) -> Result<String, String> {
    let app = &di.classes[&di.entry_class];
    let fields = app
        .ctor_params
        .iter()
        .enumerate()
        .map(|(i, p)| {
            (
                p.name.clone(),
                ((i + app.instance_fields.len()) as u32, p.type_name.clone()),
            )
        })
        .collect();
    let mut emit = FnEmit::new_method(
        &[],
        HashMap::new(),
        MethodContext {
            class_name: app.name.clone(),
            fields,
        },
        di,
        ValType::Struct(HTTP_RESPONSE_STRUCT.into()),
        literals,
        false,
    );
    emit.http_callback = true;
    emit.layers = layers(di, &di.entry_class, &di.entry_method);
    emit.emit_line("  %this = load ptr, ptr %ctx".into());
    emit.emit_line("  %slot = getelementptr ptr, ptr %ctx, i32 1".into());
    emit.emit_line("  %handler = load ptr, ptr %slot".into());
    emit.emit_line(init_state("%this"));
    emit.emit_line("  %http.out = getelementptr %Naxus.State, ptr %nx.state, i32 0, i32 4".into());
    emit.emit_line("  store ptr %nx.out, ptr %http.out".into());
    emit.start_layers()?;
    let target = symbol(di, handler, "handle");
    let instance = if di.decorator_artifacts.server.as_deref() == Some(handler) {
        request_instance(
            di,
            &mut emit,
            handler,
            "%handler".into(),
            &mut HashMap::new(),
        )
    } else {
        "%handler".into()
    };
    emit.emit_line(format!(
        "  %response = call ptr @{target}(ptr {instance}, ptr %nx.out, ptr %req, ptr %nx.state)"
    ));
    emit.guard()?;
    emit.own_temp("%nx.out", &ValType::Struct(HTTP_RESPONSE_STRUCT.into()));
    emit.end_layers()?;
    emit.take_temp("%nx.out");
    emit.emit_line("  ret ptr %response".into());
    Ok(format!(
        "define internal ptr @nx.http.{handler}(ptr %ctx, ptr %nx.out, ptr %req) {{\n{}}}\n",
        emit.finish_body()
    ))
}

pub(super) fn layers<'a>(di: &'a ResolvedDi, class: &str, method: &str) -> &'a [CallComposition] {
    di.decorator_artifacts
        .entries
        .get(&(class.into(), method.into()))
        .map_or(&[], Vec::as_slice)
}

// 1..=3 status, 4 handled, 5..=8 allocation/handle, 9..=10 C boundary.
// Only user errors carry a payload. Keep these tags above all built-in errors.
pub(super) const INVALID_C_STRING: i32 = 9;
pub(super) const C_INTEGER_RANGE: i32 = 10;
const FIRST_STRUCT: usize = C_INTEGER_RANGE as usize + 1;
pub(super) fn drop_function(out: &mut String, di: &ResolvedDi) {
    out.push_str("define internal void @nx.drop.error(ptr %state) {\nentry:\n  %tag = load i32, ptr %state\n  %slot = getelementptr %Naxus.State, ptr %state, i32 0, i32 2\n  %payload = load ptr, ptr %slot\n  switch i32 %tag, label %done [\n");
    for (i, _) in di.decorator_artifacts.errors.iter().enumerate() {
        out.push_str(&format!("    i32 {}, label %drop.{i}\n", FIRST_STRUCT + i));
    }
    out.push_str("  ]\n");
    for (i, ty) in di.decorator_artifacts.errors.iter().enumerate() {
        out.push_str(&format!("drop.{i}:\n  call void @naxus_drop_fields_{ty}(ptr %payload)\n  call void @free(ptr %payload)\n  store ptr null, ptr %slot\n  br label %done\n"));
    }
    out.push_str("done:\n  ret void\n}\n");
}

impl FnEmit<'_> {
    fn error_tag(&self, ty: &str) -> Option<usize> {
        self.di?
            .decorator_artifacts
            .errors
            .iter()
            .position(|name| name == ty)
            .map(|i| i + FIRST_STRUCT)
    }

    pub(super) fn emit_throw(&mut self, expr: &Expr) -> Result<(), String> {
        let (value, ValType::Struct(ty)) = self.emit_expr(expr)? else {
            return Err("throw には struct が必要です".into());
        };
        self.throw_payload(value, &ty)
    }

    pub(super) fn throw_payload(&mut self, value: String, ty: &str) -> Result<(), String> {
        let tag = self
            .error_tag(ty)
            .ok_or_else(|| format!("throw の型 {ty} が未解決です"))?;
        let size = self.fresh_tmp();
        let heap = self.fresh_tmp();
        let data = self.fresh_tmp();
        let slot = self.fresh_tmp();
        self.emit_line(format!(
            "  {size} = ptrtoint ptr getelementptr (%{ty}, ptr null, i32 1) to i64"
        ));
        let alloc = super::allocate_value(self.di.unwrap(), ty, &size);
        self.emit_line(format!("  {heap} = call ptr {alloc}"));
        self.require_allocation(&heap)?;
        self.emit_line(format!("  {data} = load %{ty}, ptr {value}"));
        self.emit_line(format!("  store %{ty} {data}, ptr {heap}"));
        self.take_temp(&value);
        self.emit_line(format!(
            "  {slot} = getelementptr %Naxus.State, ptr %nx.state, i32 0, i32 2"
        ));
        self.emit_line(format!("  store ptr {heap}, ptr {slot}"));
        self.emit_line(format!("  store i32 {tag}, ptr %nx.state"));
        self.unwind()
    }

    fn convert_error(&mut self, owner: &str, method: &str, ty: &str) -> Result<(), String> {
        let (predicate, tag) = if ty == "Error" {
            ("uge", 5)
        } else if let Some(tag) = self.error_tag(ty) {
            ("eq", tag)
        } else {
            return Ok(());
        };
        let caller = &self.method_ctx.as_ref().unwrap().class_name.clone();
        let di = self.di.unwrap();
        let field = &di.classes[caller]
            .ctor_params
            .iter()
            .find(|p| p.type_name == owner)
            .unwrap()
            .name;
        let ret = method_return_type(di, owner, method).map_err(|d| d.to_string())?;
        let code = self.fresh_tmp();
        let matches = self.fresh_tmp();
        let convert = self.fresh_label("map");
        let done = self.fresh_label("mapped");
        self.emit_line(format!("  {code} = load i32, ptr %nx.state"));
        self.emit_line(format!("  {matches} = icmp {predicate} i32 {code}, {tag}"));
        self.emit_line(format!(
            "  br i1 {matches}, label %{convert}, label %{done}"
        ));
        self.start_block(convert);
        let (instance, _) = self.emit_class_field_load(caller, "%this", field)?;
        let state = self.fresh_tmp();
        let payload = self.fresh_tmp();
        let result = self.fresh_tmp();
        self.emit_line(format!("  {state} = load %Naxus.State, ptr %nx.state"));
        self.emit_line(format!(
            "  {payload} = extractvalue %Naxus.State {state}, 2"
        ));
        // A successful recovery continues with a clean state. Only the
        // saved state owns the payload while the mapper borrows it.
        let clean = self.fresh_tmp();
        self.emit_line(format!(
            "  {clean} = insertvalue %Naxus.State {state}, ptr null, 2"
        ));
        self.emit_line(format!("  store %Naxus.State {clean}, ptr %nx.state"));
        self.emit_line("  store i32 0, ptr %nx.state".into());
        let output =
            if self.method_boundary && matches!(ret, ValType::Struct(_) | ValType::Array { .. }) {
                ", ptr %nx.out".into()
            } else if matches!(ret, ValType::Struct(_)) {
                let ptr = self.fresh_tmp();
                self.emit_line(format!("  {ptr} = extractvalue %Naxus.State {state}, 4"));
                format!(", ptr {ptr}")
            } else {
                String::new()
            };
        let assign = if ret == ValType::Void {
            String::new()
        } else {
            format!("{result} = ")
        };
        self.emit_line(format!(
            "  {assign}call {} @{}(ptr {instance}{output}, ptr {payload}, ptr %nx.state)",
            llvm_val_type(&ret),
            method_symbol(owner, method)
        ));
        if self.method_boundary {
            // A failed mapper leaves the new throw in the caller's state.
            // Never feed it back through the same mapper or a local fallback.
            self.release_previous(&state);
            if ret == ValType::Void {
                self.emit_line("  ret void".into());
            } else {
                self.emit_line(format!("  ret {} {result}", llvm_val_type(&ret)));
            }
            self.start_block(done);
            return Ok(());
        }
        let next = self.fresh_tmp();
        let ok = self.fresh_tmp();
        let handled = self.fresh_label("converted");
        self.emit_line(format!("  {next} = load i32, ptr %nx.state"));
        self.emit_line(format!("  {ok} = icmp eq i32 {next}, 0"));
        self.emit_line("  call void @nx.drop.error(ptr %nx.state)".into());
        self.emit_line(format!("  store %Naxus.State {state}, ptr %nx.state"));
        self.emit_line("  call void @nx.drop.error(ptr %nx.state)".into());
        self.emit_line("  store i32 5, ptr %nx.state".into());
        self.emit_line(format!("  br i1 {ok}, label %{handled}, label %{done}"));
        self.start_block(handled);
        if ret == ValType::Double {
            let slot = self.fresh_tmp();
            self.emit_line(format!(
                "  {slot} = getelementptr %Naxus.State, ptr %nx.state, i32 0, i32 3"
            ));
            self.emit_line(format!("  store double {result}, ptr {slot}"));
        }
        self.emit_line("  store i32 4, ptr %nx.state".into());
        self.emit_line(format!("  br label %{done}"));
        self.start_block(done);
        Ok(())
    }
}
