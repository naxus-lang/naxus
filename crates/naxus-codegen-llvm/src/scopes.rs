//! Child arenas are lexical. The provider index and every constructor edge are
//! known at compile time; the only runtime data shared between openings is a
//! table of this application's already-initialized instances.

use super::{Block, Expr, FunctionEmitter, HashMap, ResolvedDi, ValType, di::init_call};
use naxus_syntax::layout::layout_for_order;
use std::collections::HashSet;

#[cfg(test)]
#[path = "scopes.test.rs"]
mod tests;

pub(super) const APP_SCOPE: &str = "AppScope";

pub(super) fn emitted_providers(di: &ResolvedDi) -> impl Iterator<Item = &String> {
    let mut seen = HashSet::new();
    di.providers
        .iter()
        .chain(di.scope_providers.values().flatten())
        .filter(move |&name| seen.insert(name.as_str()))
}

pub(super) fn emit_app_scope_table(
    out: &mut String,
    di: &ResolvedDi,
    instances: &HashMap<String, String>,
) -> Result<(), String> {
    let app_scope = instances
        .get(APP_SCOPE)
        .ok_or("withScope を使うには AppScope のインスタンスが必要です")?;
    // The bootstrap frame outlives run(), including all synchronous callbacks.
    out.push_str(&format!(
        "  %app.providers = alloca ptr, i64 {}, align 8\n",
        di.providers.len()
    ));
    for (index, provider) in di.providers.iter().enumerate() {
        let instance = instances
            .get(provider)
            .ok_or_else(|| format!("共有インスタンスがありません: {provider}"))?;
        out.push_str(&format!(
            "  %app.slot.{index} = getelementptr ptr, ptr %app.providers, i64 {index}\n  store ptr {instance}, ptr %app.slot.{index}, align 8\n"
        ));
    }
    out.push_str(&format!(
        "  %app.scope.slot = getelementptr %AppScope, ptr {app_scope}, i32 0, i32 0\n  store ptr %app.providers, ptr %app.scope.slot, align 8\n"
    ));
    Ok(())
}

pub(super) struct ScopeFrame {
    pub(super) arena: String,
    binding: String,
    region: bool,
    pool: Option<String>,
    // Only the child providers are exposed through this callback binding.
    instances: HashMap<String, String>,
}

impl FunctionEmitter<'_> {
    pub(super) fn pool_operation(
        &mut self,
        receiver: &Expr,
        method: &str,
        args: &[Expr],
    ) -> Result<Option<(String, ValType)>, String> {
        let Expr::Variable { name, .. } = receiver else {
            return Ok(None);
        };
        let Some((pool, row)) = self
            .scopes
            .iter()
            .rev()
            .find(|f| f.binding == *name)
            .and_then(|f| Some((f.arena.clone(), f.pool.clone()?)))
        else {
            return Ok(None);
        };
        let arg = self.emit_expr(&args[0])?.0;
        let result = self.fresh_tmp();
        let status = self.fresh_tmp();
        let ok = self.fresh_tmp();
        let ty = match method {
            "insert" => {
                self.emit_line(format!(
                    "  {result} = call i64 @naxus_pool_insert(ptr {pool}, ptr {arg})"
                ));
                self.emit_line(format!("  {ok} = icmp ne i64 {result}, 0"));
                self.branch_failure(ok, 6)?;
                ValType::Int
            }
            "get" => {
                self.body.alloca(format!("  {result} = alloca %{row}"));
                self.emit_line(format!(
                    "  {status} = call i32 @naxus_pool_get(ptr {pool}, i64 {arg}, ptr {result})"
                ));
                self.emit_line(format!("  {ok} = icmp ne i32 {status}, 0"));
                self.branch_failure(ok, 7)?;
                ValType::Struct(row)
            }
            "remove" | "has" => {
                self.emit_line(format!(
                    "  {status} = call i32 @naxus_pool_{method}(ptr {pool}, i64 {arg})"
                ));
                self.emit_line(format!("  {result} = trunc i32 {status} to i8"));
                ValType::Bool
            }
            _ => return Err("Pool の操作が不正です".into()),
        };
        Ok(Some((result, ty)))
    }

    pub(super) fn region(&self, binding: &str) -> Result<String, String> {
        self.scopes
            .iter()
            .rev()
            .find(|f| f.region && f.binding == binding)
            .map(|f| f.arena.clone())
            .ok_or_else(|| format!("Arena {binding} の有効範囲外です"))
    }
    pub(super) fn close_scope(&mut self, i: usize) {
        let mut detach = Vec::new();
        for (name, instance) in &self.scopes[i].instances {
            if let Some(slot) = self.di.unwrap().classes[name]
                .instance_fields
                .iter()
                .position(|f| f.name == "#tickets")
            {
                detach.push((name.clone(), instance.clone(), slot));
            }
        }
        detach.sort();
        for (name, instance, slot) in detach {
            let address = self.fresh_tmp();
            self.emit_line(format!(
                "  {address} = getelementptr %{name}, ptr {instance}, i32 0, i32 {slot}"
            ));
            self.emit_line(format!("  call void @nx_rx_detach(ptr {address})"));
        }
        let frame = &self.scopes[i];
        let release = if frame.region {
            "naxus_region_close"
        } else {
            "free"
        };
        self.emit_line(format!("  call void @{release}(ptr {})", frame.arena));
    }
    pub(super) fn emit_with_scope(
        &mut self,
        field: &str,
        scope: &str,
        binding: &str,
        body: &Block,
    ) -> Result<(), String> {
        if scope.starts_with('#') {
            let arena = self.fresh_tmp();
            let pool = scope.strip_prefix("#pool:").map(str::to_owned);
            if let Some(row) = &pool {
                let l = &self.di.unwrap().layouts[row];
                self.emit_line(format!(
                    "  {arena} = call ptr @naxus_pool_new(i64 {field}, i64 {}, i64 {})",
                    l.size, l.align
                ));
            } else if scope == "#frame" {
                let parent = self.region(field)?;
                self.emit_line(format!(
                    "  {arena} = call ptr @naxus_frame_new(ptr {parent})"
                ));
            } else if let Some(provider) = scope.strip_prefix("#arena:") {
                self.emit_line(format!(
                    "  {arena} = call ptr @naxus_region_open_{provider}(i64 {field})"
                ));
            } else {
                self.emit_line(format!(
                    "  {arena} = call ptr @naxus_arena_new(i64 {field})"
                ));
            }
            self.require_allocation(&arena)?;
            self.scopes.push(ScopeFrame {
                arena,
                pool,
                region: true,
                binding: binding.into(),
                instances: HashMap::new(),
            });
            let locals = self.local_allocas.clone();
            let json = self.last_json_decode_ok.clone();
            self.emit_block(body, false)?;
            self.local_allocas = locals;
            self.last_json_decode_ok = json;
            if !self.returned {
                self.close_scope(self.scopes.len() - 1);
            }
            self.scopes.pop();
            return Ok(());
        }
        let di = self.di.ok_or("withScope の DI 情報がありません")?;
        let order = di
            .scope_providers
            .get(scope)
            .ok_or_else(|| format!("子スコープの配置計画がありません: {scope}"))?;
        let layout = layout_for_order(di, order)?;
        let (app_scope, ty) = self.emit_field_ptr(&Expr::This, field)?;
        if !matches!(ty, ValType::ClassInstance(name) if name == APP_SCOPE) {
            return Err(format!(
                "this.{field}.withScope の受け手は AppScope に限ります"
            ));
        }
        let table_slot = self.fresh_tmp();
        let app_table = self.fresh_tmp();
        self.emit_line(format!(
            "  {table_slot} = getelementptr %AppScope, ptr {app_scope}, i32 0, i32 0"
        ));
        self.emit_line(format!(
            "  {app_table} = load ptr, ptr {table_slot}, align 8"
        ));

        let arena = self.fresh_tmp();
        // malloc(0) may return null without an allocation failure.
        self.emit_line(format!(
            "  {arena} = call ptr @malloc(i64 {})",
            layout.total_bytes.max(1)
        ));
        self.require_allocation(&arena)?;
        let mut instances = HashMap::<String, String>::new();
        let mut parents = HashMap::<String, String>::new();
        for slot in &layout.slots {
            let instance = self.fresh_tmp();
            self.emit_line(format!(
                "  {instance} = getelementptr i8, ptr {arena}, i64 {}",
                slot.offset
            ));
            let class = &di.classes[&slot.name];
            let call = init_call(class, &instance, |dep| {
                if let Some(ptr) = instances.get(dep).or_else(|| parents.get(dep)) {
                    return Ok(ptr.clone());
                }
                let ptr = self.load_app_provider(&app_table, dep)?;
                parents.insert(dep.to_string(), ptr.clone());
                Ok(ptr)
            })?;
            self.emit_line(call);
            instances.insert(slot.name.clone(), instance);
        }

        self.scopes.push(ScopeFrame {
            arena: arena.clone(),
            region: false,
            pool: None,
            binding: binding.to_string(),
            instances,
        });
        let outer_locals = self.local_allocas.clone();
        let outer_json = self.last_json_decode_ok.clone();
        self.emit_block(body, false)?;
        self.local_allocas = outer_locals;
        self.last_json_decode_ok = outer_json;
        if !self.returned {
            self.close_scope(self.scopes.len() - 1);
        }
        self.scopes.pop();
        Ok(())
    }

    fn load_app_provider(&mut self, table: &str, name: &str) -> Result<String, String> {
        let index = self
            .di
            .and_then(|di| di.providers.iter().position(|p| p == name))
            .ok_or_else(|| format!("共有プロバイダに {name} がありません"))?;
        let slot = self.fresh_tmp();
        let ptr = self.fresh_tmp();
        self.emit_line(format!(
            "  {slot} = getelementptr ptr, ptr {table}, i64 {index}"
        ));
        self.emit_line(format!("  {ptr} = load ptr, ptr {slot}, align 8"));
        Ok(ptr)
    }

    // Called only for a method receiver, never for a standalone value.
    pub(super) fn scoped_receiver(
        &mut self,
        receiver: &Expr,
    ) -> Result<Option<(String, String)>, String> {
        let Expr::MethodCall {
            receiver,
            method,
            args,
            type_args,
            ..
        } = receiver
        else {
            return Ok(None);
        };
        let Expr::Variable { name, .. } = receiver.as_ref() else {
            return Ok(None);
        };
        let Some(frame) = self.scopes.iter().rev().find(|f| f.binding == *name) else {
            return Ok(None);
        };
        let [provider] = type_args.as_slice() else {
            return Err(format!("{name}.resolve<T>() の型引数は 1 個です"));
        };
        if method != "resolve" || !args.is_empty() {
            return Err(format!("スコープ {name} では resolve<T>() のみ使えます"));
        }
        let ptr = frame
            .instances
            .get(provider)
            .ok_or_else(|| format!("{name} の子スコープに {provider} がありません"))?;
        Ok(Some((ptr.clone(), provider.clone())))
    }
}
