use super::*;

mod blocks;
mod locals;
mod transaction;

pub(super) struct MethodContext {
    pub(super) class_name: String,
    pub(super) fields: HashMap<String, (u32, String)>,
}

pub(super) struct FunctionEmitter<'a> {
    pub(super) param_names: HashMap<String, ()>,
    pub(super) param_val_types: HashMap<String, ValType>,
    pub(super) local_allocas: HashMap<String, (String, ValType)>,
    pub(super) cleanup: cleanup::Cleanup,
    pub(super) flow: async_flow::State,
    pub(super) scopes: Vec<ScopeFrame>,
    pub(super) body: blocks::Body,
    pub(super) returned: bool,
    pub(super) method_ctx: Option<MethodContext>,
    pub(super) di: Option<&'a ResolvedDi>,
    pub(super) calls: Option<&'a naxus_syntax::analysis::ResolvedCalls>,
    pub(super) return_type: ValType,
    pub(super) string_literals: &'a mut Vec<String>,
    pub(super) last_json_decode_ok: Option<String>,
    pub(super) transaction: transaction::State,
    pub(super) layers: &'a [naxus_syntax::CallComposition],
    pub(super) active: usize,
    pub(super) http_callback: bool,
    pub(super) method_boundary: bool,
    pub(super) use_out: bool,
    pub(super) string_cursors: HashMap<(String, bool), String>,
    pub(super) in_hook: bool,
    pub(super) routing: bool,
    pub(super) after_calls: &'a [Expr],
}

impl<'a> FunctionEmitter<'a> {
    pub(super) fn new_method(
        args: &[String],
        param_val_types: HashMap<String, ValType>,
        ctx: MethodContext,
        di: &'a ResolvedDi,
        return_type: ValType,
        string_literals: &'a mut Vec<String>,
        transactional: bool,
    ) -> Self {
        Self::new_inner(
            args,
            param_val_types,
            Some(ctx),
            Some(di),
            return_type,
            string_literals,
            transactional,
        )
    }

    pub(super) fn emit_calls(&mut self, calls: &[Expr]) -> Result<(), String> {
        for call in calls {
            let mark = self.temp_mark();
            self.emit_expr(call)?;
            self.finish_temps(mark);
        }
        Ok(())
    }

    pub(super) fn new_inner(
        args: &[String],
        param_val_types: HashMap<String, ValType>,
        method_ctx: Option<MethodContext>,
        di: Option<&'a ResolvedDi>,
        return_type: ValType,
        string_literals: &'a mut Vec<String>,
        transactional: bool,
    ) -> Self {
        let param_names = args.iter().map(|a| (a.clone(), ())).collect();
        Self {
            param_names,
            param_val_types,
            local_allocas: HashMap::new(),
            cleanup: cleanup::Cleanup::default(),
            flow: async_flow::State::default(),
            scopes: Vec::new(),
            body: blocks::Body::new(),
            returned: false,
            method_ctx,
            di,
            calls: None,
            return_type,
            string_literals,
            last_json_decode_ok: None,
            transaction: transaction::State {
                enabled: transactional,
                ..Default::default()
            },
            layers: &[],
            active: 0,
            http_callback: false,
            method_boundary: false,
            use_out: false,
            string_cursors: Default::default(),
            in_hook: false,
            routing: false,
            after_calls: &[],
        }
    }

    pub(super) fn fresh_tmp(&mut self) -> String {
        self.body.fresh_tmp()
    }
    pub(super) fn fresh_label(&mut self, prefix: &str) -> String {
        self.body.fresh_label(prefix)
    }
    pub(super) fn emit_line(&mut self, line: String) {
        self.body.emit_line(line)
    }
    pub(super) fn start_block(&mut self, label: String) {
        self.body.start_block(label)
    }
    pub(super) fn finish_body(&self) -> String {
        self.body.render(self.flow.events)
    }
}
