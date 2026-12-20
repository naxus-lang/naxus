use super::*;

impl FunctionEmitter<'_> {
    pub(super) fn emit_block(
        &mut self,
        block: &Block,
        tail_expr_ok: bool,
    ) -> Result<Option<String>, String> {
        let mark = self.local_mark();
        let outer = self.local_allocas.clone();
        let outer_json = self.last_json_decode_ok.clone();
        let mut last_val = None;
        for stmt in &block.stmts {
            if self.returned {
                break;
            }
            last_val = self.emit_stmt(stmt)?;
        }
        self.leave_block(mark);
        self.local_allocas = outer;
        self.last_json_decode_ok = outer_json;
        Ok(if tail_expr_ok { last_val } else { None })
    }

    pub(super) fn emit_stmt(&mut self, stmt: &Stmt) -> Result<Option<String>, String> {
        let mark = self.temp_mark();
        let result = self.emit_stmt_inner(stmt)?;
        if !self.returned {
            self.finish_temps(mark);
        }
        Ok(result)
    }

    pub(super) fn emit_stmt_inner(&mut self, stmt: &Stmt) -> Result<Option<String>, String> {
        match stmt {
            Stmt::Let {
                name,
                type_ann,
                init,
            } => {
                if let (Some(tr), Some(Expr::Null)) = (type_ann, init)
                    && tr.name == "Ptr"
                {
                    let t =
                        naxus_syntax::resolve_type_ref(self.di.ok_or("型情報がありません")?, tr)
                            .map_err(|e| e.to_string())?;
                    self.local_allocas.insert(name.clone(), ("null".into(), t));
                    return Ok(None);
                }
                self.declare_local(name, init.as_ref())?;
                Ok(None)
            }
            Stmt::SetField { field, value } if self.current_object().is_some() => {
                self.emit_object_set_field(field, value)?;
                Ok(None)
            }
            Stmt::SetField { field, value } => {
                let (addr, ty) = self.this_field_address(field)?;
                if let ValType::Nullable(inner) = &ty
                    && matches!(**inner, ValType::NativeHandle(_))
                {
                    let new = if matches!(value, Expr::Null) {
                        "null".to_owned()
                    } else {
                        self.emit_expr(value)?.0
                    };
                    let old = self.load_local(&addr, &ty);
                    self.emit_line(format!("  store ptr {new}, ptr {addr}, align 8"));
                    self.take_temp(&new);
                    self.emit_drop(&old, inner);
                    return Ok(None);
                }
                if ty == ValType::Native && matches!(value, Expr::Null) {
                    self.store_val(&addr, ty, "null")?;
                    return Ok(None);
                }
                let (v, value_ty) = self.emit_expr(value)?;
                if !matches!(ty, ValType::Int | ValType::Double | ValType::Native) || value_ty != ty
                {
                    return Err(format!("this.{field} への代入の型が一致しません"));
                }
                self.store_val(&addr, ty, &v)?;
                Ok(None)
            }
            Stmt::WithScope {
                field,
                scope,
                binding,
                body,
            } => {
                self.emit_with_scope(field, scope, binding, body)?;
                Ok(None)
            }
            Stmt::Throw(expr) => {
                self.emit_throw(expr)?;
                self.returned = true;
                Ok(None)
            }
            Stmt::Return(expr) => {
                if !self.scopes.is_empty() {
                    return Err("withScope の本体では return を使えません".to_string());
                }
                let (value, _) = self.emit_expr_target(
                    expr,
                    matches!(self.return_type, ValType::Struct(_) | ValType::Array { .. }),
                )?;
                // Snapshot borrowed strings before hooks can mutate their owner.
                let string_result = matches!(self.return_type, ValType::String | ValType::Decimal)
                    || matches!(&self.return_type,ValType::Nullable(inner) if **inner==ValType::String);
                let value = if string_result {
                    self.owned_string(&value)
                } else {
                    value
                };
                if string_result {
                    self.own_temp(&value, &ValType::String);
                }
                self.emit_calls(self.after_calls)?;
                self.emit_transactional_end()?;
                self.end_layers()?;
                if string_result {
                    self.take_temp(&value);
                }
                let result = match self.return_type.clone() {
                    ValType::Array { element, len } => {
                        self.copy_array("%nx.out", &value, element, len);
                        "%nx.out".into()
                    }
                    ValType::Struct(name) => {
                        self.give_away(expr, &value);
                        if value != "%nx.out" {
                            let fields = self.fresh_tmp();
                            self.emit_line(format!("  {fields} = load %{name}, ptr {value}"));
                            self.emit_line(format!("  store %{name} {fields}, ptr %nx.out"));
                        }
                        "%nx.out".to_string()
                    }
                    ValType::Object(_)
                    | ValType::ListInstance { .. }
                    | ValType::MapInstance { .. } => {
                        self.give_away(expr, &value);
                        value
                    }
                    _ => value,
                };
                self.finish_temps(0);
                self.emit_drops(0);
                let ret_llvm = llvm_val_type(&self.return_type);
                self.emit_line(format!("  ret {ret_llvm} {result}"));
                self.returned = true;
                Ok(None)
            }
            Stmt::Expr(expr) => Ok(Some(self.emit_expr(expr)?.0)),
            Stmt::Match { subject, arms } => {
                self.emit_match(subject, arms)?;
                Ok(None)
            }
            Stmt::If { cond, .. } if matches!(cond,Expr::Call{callee,..} if callee=="#rx:check") => {
                Ok(None)
            }
            Stmt::If {
                cond,
                then_branch,
                else_branch,
            } => self.emit_if_stmt(cond, then_branch, else_branch.as_ref()),
            Stmt::For {
                init,
                cond,
                step,
                body,
            } => self.emit_for_stmt(init.as_deref(), cond.as_ref(), step.as_ref(), body),
            Stmt::Block(b) => self.emit_block(b, false),
        }
    }

    pub(super) fn emit_if_stmt(
        &mut self,
        cond: &Expr,
        then_branch: &Block,
        else_branch: Option<&Block>,
    ) -> Result<Option<String>, String> {
        let cmp = self.emit_condition_i1(cond)?;
        let then_label = self.fresh_label("then");
        let else_label = self.fresh_label("else");
        let merge_label = self.fresh_label("ifcont");
        self.emit_line(format!(
            "  br i1 {cmp}, label %{then_label}, label %{else_label}"
        ));

        self.start_block(then_label.clone());
        self.emit_block(then_branch, false)?;
        if !self.returned {
            self.emit_line(format!("  br label %{merge_label}"));
        }
        let then_ret = self.returned;
        self.returned = false;

        self.start_block(else_label.clone());
        if let Some(eb) = else_branch {
            self.emit_block(eb, false)?;
        }
        if !self.returned {
            self.emit_line(format!("  br label %{merge_label}"));
        }
        let else_ret = self.returned;
        self.returned = then_ret && else_ret;

        if !(then_ret && else_ret) {
            self.start_block(merge_label);
        }
        Ok(None)
    }

    pub(super) fn emit_for_stmt(
        &mut self,
        init: Option<&Stmt>,
        cond: Option<&Expr>,
        step: Option<&Expr>,
        body: &Block,
    ) -> Result<Option<String>, String> {
        let mark = self.local_mark();
        let outer = self.local_allocas.clone();
        let outer_json = self.last_json_decode_ok.clone();
        if let Some(init_stmt) = init {
            self.emit_stmt(init_stmt)?;
        }
        let header = self.fresh_label("forcond");
        let body_label = self.fresh_label("forbody");
        let step_label = self.fresh_label("forstep");
        let exit_label = self.fresh_label("forexit");

        self.emit_line(format!("  br label %{header}"));
        self.start_block(header.clone());
        if let Some(c) = cond {
            let cmp = self.emit_condition_i1(c)?;
            self.emit_line(format!(
                "  br i1 {cmp}, label %{body_label}, label %{exit_label}"
            ));
        } else {
            self.emit_line(format!("  br label %{body_label}"));
        }
        self.start_block(body_label.clone());
        self.emit_block(body, false)?;
        if !self.returned {
            self.emit_line(format!("  br label %{step_label}"));
            self.start_block(step_label);
            if let Some(s) = step {
                let temps = self.temp_mark();
                let _ = self.emit_expr(s)?;
                self.finish_temps(temps);
            }
            self.emit_line(format!("  br label %{header}"));
        } else if cond.is_none() {
            self.leave_block(mark);
            return Ok(None); // 無条件ループの本体は必ず return する。
        }
        self.returned = false; // 条件が最初から偽なら本体は実行されない。
        self.start_block(exit_label);
        self.leave_block(mark);
        self.local_allocas = outer;
        self.last_json_decode_ok = outer_json;
        Ok(None)
    }
}
