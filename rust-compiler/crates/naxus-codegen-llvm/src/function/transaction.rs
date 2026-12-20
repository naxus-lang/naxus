use super::super::*;

#[derive(Default)]
pub(crate) struct State {
    pub(crate) enabled: bool,
    pub(crate) active: bool,
    pub(super) pg_owner: Option<String>,
}

impl FunctionEmitter<'_> {
    pub(crate) fn emit_transactional_begin(&mut self) -> Result<(), String> {
        if !self.transaction.enabled {
            return Ok(());
        }
        if self.transaction.pg_owner.is_some() {
            return Ok(());
        }
        let spec = self.transaction_spec()?.clone();
        let (class_name, pg_idx) = {
            let ctx = self
                .method_ctx
                .as_ref()
                .ok_or_else(|| "内部エラー: transactional メソッド ctx がありません".to_string())?;
            let idx = ctx
                .fields
                .values()
                .filter(|(_, ty)| ty.as_str() == spec.owner)
                .map(|(index, _)| *index)
                .min()
                .ok_or_else(|| {
                    format!(
                        "class {}: トランザクションには ctor 注入の {} が必要です",
                        ctx.class_name, spec.owner
                    )
                })?;
            (ctx.class_name.clone(), idx)
        };
        let tmp_gep = self.fresh_tmp();
        let pg_inst = self.fresh_tmp();
        self.emit_line(format!(
            "  {tmp_gep} = getelementptr {}, ptr %this, i32 0, i32 {pg_idx}",
            type_symbol(&class_name)
        ));
        self.emit_line(format!("  {pg_inst} = load ptr, ptr {tmp_gep}, align 8"));
        self.transaction.pg_owner = Some(pg_inst.clone());
        let begin = method_symbol(&spec.owner, &spec.begin);
        self.emit_line(format!(
            "  %txn.status = call double @{begin}(ptr {pg_inst}, ptr %nx.state)"
        ));
        self.guard()?;
        self.require_status("%txn.status", 1)?;
        self.transaction.active = true;
        Ok(())
    }

    fn transaction_spec(&self) -> Result<naxus_syntax::TransactionSpec, String> {
        self.di
            .and_then(|di| di.decorator_artifacts.transaction.clone())
            .ok_or_else(|| "トランザクションの開始と終了が宣言されていません".to_string())
    }

    fn transaction_handle(&mut self, owner: &str) -> Result<String, String> {
        let spec = self.transaction_spec()?;
        self.emit_pg_handle(&spec.owner, owner, &spec.handle)
    }

    pub(crate) fn emit_transactional_end(&mut self) -> Result<(), String> {
        if !self.transaction.enabled {
            return Ok(());
        }
        self.transaction.active = false;
        self.end_transaction(true)?;
        self.transaction.active = true;
        Ok(())
    }

    pub(crate) fn end_transaction(&mut self, commit: bool) -> Result<(), String> {
        let owner = self
            .transaction
            .pg_owner
            .clone()
            .ok_or("トランザクションの接続がありません")?;
        let spec = self.transaction_spec()?;
        let handle = self.transaction_handle(&owner)?;
        let end = method_symbol(&spec.owner, &spec.end);
        let status = self.fresh_tmp();
        let flag = if commit { "1.0" } else { "0.0" };
        let saved = self.fresh_tmp();
        if !commit {
            self.emit_line(format!("  {saved} = load %Naxus.State, ptr %nx.state"));
            self.emit_line("  store i32 0, ptr %nx.state".into());
        }
        self.emit_line(format!("  {status} = call double @{end}(ptr {owner}, ptr {handle}, double {flag}, ptr %nx.state)"));
        if commit {
            self.guard()?;
            self.require_status(&status, 2)?;
        } else {
            self.emit_line(format!("  store %Naxus.State {saved}, ptr %nx.state"));
        }
        Ok(())
    }
}
