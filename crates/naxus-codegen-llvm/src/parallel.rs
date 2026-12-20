//! Stack-resident capture records. A call either waits before returning or
//! belongs to a lexical group whose cleanup joins before outer slots expire.
use super::*;
use naxus_syntax::{
    ValType as V,
    parallel::{Callback, Kind, id},
};

pub(super) fn declarations(s: &mut String) {
    s.push_str(
        "declare ptr @naxus_threads_scope()
declare ptr @naxus_threads_spawn(ptr, ptr, ptr, ptr, ptr)
declare i64 @naxus_threads_join(ptr, ptr, ptr)
declare void @naxus_threads_finish(ptr, ptr, ptr)
declare void @naxus_threads_leave(ptr, ptr, ptr)
declare ptr @naxus_threads_pool(i64)
declare void @naxus_threads_pool_free(ptr)
declare ptr @naxus_threads_mutex(ptr)
declare i64 @naxus_threads_lock(ptr, ptr, ptr, ptr)
declare void @naxus_threads_unlock_free(ptr)
declare ptr @naxus_threads_channel(i64)
declare void @naxus_threads_channel_free(ptr)
declare i64 @naxus_threads_transfer(ptr, i32, i64, ptr)
declare void @naxus_threads_close(ptr)
declare i64 @naxus_threads_batch(ptr, i32, i64, ptr, ptr, ptr, ptr, ptr, ptr, ptr)
",
    );
}
pub(super) fn callbacks(
    out: &mut String,
    di: &ResolvedDi,
    literals: &mut Vec<String>,
) -> Result<(), String> {
    for (id, op) in di.parallel.iter().enumerate() {
        let (callbacks, source): (&[Callback], _) = match &op.kind {
            Kind::Spawn(c) | Kind::Lock(c) => (std::slice::from_ref(c), None),
            Kind::Batch {
                callbacks, source, ..
            } => (callbacks, source.as_ref()),
            _ => continue,
        };
        for (i, c) in callbacks.iter().enumerate() {
            let mut f = FunctionEmitter::new_inner(
                &[],
                HashMap::new(),
                None,
                Some(di),
                V::Int,
                literals,
                false,
            );
            if let Some((name, t)) = &c.binding {
                let addr = if let Some(src) = source {
                    let base = f.inst("load ptr, ptr %ctx".into());
                    if let V::ListInstance { element_type, .. } = src
                        && element_type != "int"
                    {
                        collection::list_element_ptr(&mut f, &base, "%index", element_type)?
                    } else {
                        f.inst(format!("getelementptr i64, ptr {base}, i64 %index"))
                    }
                } else {
                    "%binding".into()
                };
                f.local_allocas.insert(name.clone(), (addr, t.clone()));
            }
            for (j, (name, t)) in c.captures.iter().enumerate() {
                let slot = f.inst(format!(
                    "getelementptr ptr, ptr %ctx, i64 {}",
                    j + usize::from(source.is_some())
                ));
                let addr = f.inst(format!("load ptr, ptr {slot}"));
                f.local_allocas.insert(name.clone(), (addr, t.clone()));
            }
            let mut value = "0".to_string();
            for stmt in &c.body.stmts {
                if f.returned {
                    break;
                }
                if let Stmt::Return(e) = stmt {
                    let (v, ty) = f.emit_expr(e)?;
                    value = match llvm_val_type(&ty) {
                        "i64" => v,
                        "void" | "ptr" => "0".into(),
                        "double" => f.inst(format!("bitcast double {v} to i64")),
                        "float" => {
                            let bits = f.inst(format!("bitcast float {v} to i32"));
                            f.inst(format!("zext i32 {bits} to i64"))
                        }
                        t => f.inst(format!("zext {t} {v} to i64")),
                    };
                } else {
                    f.emit_stmt(stmt)?;
                }
            }
            if !f.returned {
                f.finish_temps(0);
                f.emit_drops(0);
                f.emit_line(format!("  ret i64 {value}"));
            }
            out.push_str(&format!("define internal i64 @nx.worker.{id}.{i}(ptr %ctx, ptr %binding, i64 %index, ptr %nx.state) {{\n{}}}\n",f.finish_body()));
        }
    }
    Ok(())
}
impl FunctionEmitter<'_> {
    fn inst(&mut self, op: String) -> String {
        let v = self.fresh_tmp();
        self.emit_line(format!("  {v} = {op}"));
        v
    }
    fn stack(&mut self, t: &str) -> String {
        let v = self.fresh_tmp();
        self.body.alloca(format!("  {v} = alloca {t}, align 8"));
        v
    }
    fn ptr_table(&mut self, values: &[String]) -> String {
        if values.is_empty() {
            return "null".into();
        }
        let base = self.stack(&format!("[{} x ptr]", values.len()));
        for (i, v) in values.iter().enumerate() {
            let slot = self.inst(format!("getelementptr ptr, ptr {base}, i64 {i}"));
            self.emit_line(format!("  store ptr {v}, ptr {slot}"));
        }
        base
    }
    fn context(&mut self, cb: &Callback, base: Option<String>) -> Result<String, String> {
        let mut items: Vec<_> = base.into_iter().collect();
        for (name, _) in &cb.captures {
            let (v, t) = self.emit_expr(&Expr::Variable {
                name: name.clone(),
                span: None,
            })?;
            if matches!(t, V::Array { .. } | V::Struct(_) | V::ListInstance { .. }) {
                items.push(v);
            } else {
                let ir = llvm_val_type(&t);
                let slot = self.stack(ir);
                self.emit_line(format!("  store {ir} {v}, ptr {slot}"));
                items.push(slot);
            }
        }
        Ok(self.ptr_table(&items))
    }
    fn unpack_worker(&mut self, v: String, t: &V) -> String {
        match llvm_val_type(t) {
            "void" => "0".into(),
            "i64" => v,
            "double" => self.inst(format!("bitcast i64 {v} to double")),
            "float" => {
                let bits = self.inst(format!("trunc i64 {v} to i32"));
                self.inst(format!("bitcast i32 {bits} to float"))
            }
            ty => self.inst(format!("trunc i64 {v} to {ty}")),
        }
    }
    fn atomic_ir(
        &mut self,
        op: &str,
        success: &str,
        failure: &str,
        t: &V,
        args: &[Expr],
    ) -> Result<String, String> {
        let ty = llvm_val_type(t);
        let align = match ty {
            "i8" => 1,
            "i32" => 4,
            _ => 8,
        };
        let (p, _) = self.emit_expr(&args[0])?;
        if op == "new" {
            let slot = self.stack(ty);
            self.emit_line(format!("  store {ty} {p}, ptr {slot}, align {align}"));
            return Ok(slot);
        }
        if op == "load" {
            return Ok(self.inst(format!(
                "load atomic {ty}, ptr {p} {success}, align {align}"
            )));
        }
        let (v, _) = self.emit_expr(&args[1])?;
        if op == "store" {
            self.emit_line(format!(
                "  store atomic {ty} {v}, ptr {p} {success}, align {align}"
            ));
            return Ok("0".into());
        }
        if op == "cmpxchg" {
            let (w, _) = self.emit_expr(&args[2])?;
            let pair = self.inst(format!(
                "cmpxchg ptr {p}, {ty} {v}, {ty} {w} {success} {failure}, align {align}"
            ));
            return Ok(self.inst(format!("extractvalue {{ {ty}, i1 }} {pair}, 0")));
        }
        Ok(self.inst(format!(
            "atomicrmw {op} ptr {p}, {ty} {v} {success}, align {align}"
        )))
    }
    pub(super) fn parallel_op(
        &mut self,
        callee: &str,
        args: &[Expr],
    ) -> Result<(String, V), String> {
        let id = id(callee);
        let plan = &self.di.unwrap().parallel[id];
        let result = plan.result.clone();
        let sym = format!("@nx.worker.{id}.0");
        let value = match &plan.kind {
            Kind::Atomic(op, s, f, t) => self.atomic_ir(op, s, f, t, args)?,
            Kind::Init(tag) => {
                let arg = match tag.as_str() {
                    "scope" => String::new(),
                    "mutex" => {
                        let (v, t) = self.emit_expr(&args[0])?;
                        let addr = if matches!(t, V::Struct(_)) {
                            v
                        } else {
                            let slot = self.stack(llvm_val_type(&t));
                            self.store_val(&slot, t, &v)?;
                            slot
                        };
                        format!("ptr {addr}")
                    }
                    _ => {
                        let size = self.emit_expr(&args[0])?.0;
                        // Literal sizes were checked by the front end. Only the
                        // internal default pool may use the sentinel zero.
                        if !matches!(args[0], Expr::Int(_)) {
                            let max = if tag == "pool" { 64 } else { i64::MAX };
                            let offset = self.inst(format!("sub i64 {size}, 1"));
                            let valid = self.inst(format!("icmp ult i64 {offset}, {max}"));
                            self.branch_failure(valid, 8)?;
                        }
                        format!("i64 {size}")
                    }
                };
                let p = self.inst(format!("call ptr @naxus_threads_{tag}({arg})"));
                self.require_allocation(&p)?;
                self.track_owner("#thread.resource", &p, result.clone());
                p
            }
            Kind::Finish => {
                let group = self.emit_expr(&args[0])?.0;
                self.emit_line(format!("  call void @naxus_threads_finish(ptr {group}, ptr %nx.state, ptr @nx.drop.error)"));
                self.guard()?;
                "0".into()
            }
            Kind::Spawn(cb) => {
                let g = self.emit_expr(&args[0])?.0;
                let binding = if cb.binding.is_some() {
                    let Expr::Variable { name, .. } = &args[1] else {
                        unreachable!()
                    };
                    self.local_allocas[name].0.clone()
                } else {
                    "null".into()
                };
                let ctx = self.context(cb, None)?;
                let job = self.inst(format!(
                    "call ptr @naxus_threads_spawn(ptr {g}, ptr {sym}, ptr {ctx}, ptr {binding}, ptr %nx.state)"
                ));
                self.guard()?;
                job
            }
            Kind::Join(owned) => {
                let job = self.emit_expr(&args[0])?.0;
                let v = self.inst(format!(
                    "call i64 @naxus_threads_join(ptr {job}, ptr %nx.state, ptr @nx.drop.error)"
                ));
                self.guard()?;
                if let Some(name) = owned {
                    let src = Expr::Variable {
                        name: name.clone(),
                        span: None,
                    };
                    let p = self.emit_expr(&src)?.0;
                    if !self.give_away(&src, &p) {
                        return Err("移動元がありません".into());
                    }
                    p
                } else {
                    self.unpack_worker(v, &result)
                }
            }
            Kind::Lock(cb) => {
                let p = self.emit_expr(&args[0])?.0;
                let ctx = self.context(cb, None)?;
                let v = self.inst(format!(
                    "call i64 @naxus_threads_lock(ptr {p}, ptr {sym}, ptr {ctx}, ptr %nx.state)"
                ));
                self.guard()?;
                self.unpack_worker(v, &result)
            }
            Kind::Send | Kind::Receive => {
                let p = self.emit_expr(&args[0])?.0;
                let (send, v) = if args.len() == 2 {
                    (1, self.emit_expr(&args[1])?.0)
                } else {
                    (0, "0".into())
                };
                let r = self.inst(format!(
                    "call i64 @naxus_threads_transfer(ptr {p}, i32 {send}, i64 {v}, ptr %nx.state)"
                ));
                self.guard()?;
                r
            }
            Kind::Close => {
                let p = self.emit_expr(&args[0])?.0;
                self.emit_line(format!("  call void @naxus_threads_close(ptr {p})"));
                "0".into()
            }
            Kind::Batch {
                method,
                callbacks,
                source,
            } => {
                let pool = self.emit_expr(&args[0])?.0;
                let mode = match method.as_str() {
                    "foreach" => 0,
                    "sum" => 1,
                    "count" => 2,
                    "map" => 3,
                    "filter" => 4,
                    "invoke" => 5,
                    _ => unreachable!(),
                };
                let (length, base) = match source {
                    None => (callbacks.len().to_string(), None),
                    Some(V::Array { len, .. }) => {
                        (len.to_string(), Some(self.emit_expr(&args[1])?.0))
                    }
                    Some(V::ListInstance { element_type, .. }) => {
                        let list = self.emit_expr(&args[1])?.0;
                        let len = collection::list_len(self, &list, element_type);
                        let base = if element_type == "int" {
                            self.inst(format!("load ptr, ptr {list}"))
                        } else {
                            list
                        };
                        (len, Some(base))
                    }
                    _ => unreachable!(),
                };
                let mut funcs = vec![];
                let mut ctxs = vec![];
                for (i, cb) in callbacks.iter().enumerate() {
                    funcs.push(format!("@nx.worker.{id}.{i}"));
                    ctxs.push(self.context(cb, base.clone())?);
                }
                let functions = self.ptr_table(&funcs);
                let contexts = self.ptr_table(&ctxs);
                let (out, push) = if matches!(result, V::ListInstance { .. }) {
                    let p = self.inst("call ptr @naxus_list_int_new()".into());
                    self.require_allocation(&p)?;
                    self.own_temp(&p, &result);
                    (p, "@naxus_list_int_push")
                } else {
                    ("null".into(), "null")
                };
                let input = base.unwrap_or_else(|| "null".into());
                let v=self.inst(format!("call i64 @naxus_threads_batch(ptr {pool}, i32 {mode}, i64 {length}, ptr {functions}, ptr {contexts}, ptr %nx.state, ptr @nx.drop.error, ptr {out}, ptr {push}, ptr {input})"));
                self.guard()?;
                if self.take_temp(&out) { out } else { v }
            }
        };
        Ok((value, result))
    }
}
