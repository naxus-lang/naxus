use super::*;

mod calls;
mod fields;
mod nullable;
pub(super) mod operators;

impl FunctionEmitter<'_> {
    pub(super) fn emit_expr(&mut self, expr: &Expr) -> Result<(String, ValType), String> {
        self.emit_expr_target(expr, false)
    }

    // A nested argument must never claim the destination of the outer call.
    pub(super) fn emit_expr_target(
        &mut self,
        expr: &Expr,
        use_out: bool,
    ) -> Result<(String, ValType), String> {
        let previous = std::mem::replace(&mut self.use_out, use_out);
        let result = self.emit_expr_inner(expr);
        self.use_out = previous;
        let (value, ty) = result?;
        if naxus_syntax::ownership::temporary(expr, &ty).is_some() {
            self.own_temp(&value, &ty);
        }
        Ok((value, ty))
    }

    fn emit_expr_inner(&mut self, expr: &Expr) -> Result<(String, ValType), String> {
        match expr {
            Expr::Call { callee, args } if callee.starts_with("#guard:") => {
                self.guard_op(callee, args)
            }
            Expr::Call { callee, .. } if callee.starts_with("#rx:borrow:") => {
                Ok((String::new(), ValType::Void))
            }
            Expr::Call { callee, args } if callee.starts_with("#rx:") => self.rx_op(callee, args),
            Expr::Call { callee, args } if callee.starts_with("#event:") => {
                self.event_op(callee, args)
            }
            Expr::Call { callee, args } if callee.starts_with(naxus_syntax::resume::PREFIX) => {
                self.resume_op(callee, args)
            }
            Expr::Call { callee, args } if callee.starts_with("#parallel:") => {
                self.parallel_op(callee, args)
            }
            Expr::Arrow { .. } => Err("未解決のアロー関数".into()),
            Expr::Number(n) => Ok((format_float(*n), ValType::Double)),
            Expr::Variant {
                name,
                variant,
                args,
                ..
            } => self.emit_variant(name, variant, args.as_deref()),
            Expr::Int(n) => Ok((n.to_string(), ValType::Int)),
            Expr::Bool(b) => Ok((if *b { "1" } else { "0" }.to_string(), ValType::Bool)),
            Expr::Null => Err(
                "null リテラルは codegen 文脈がありません（check で struct 初期化に限定）"
                    .to_string(),
            ),
            Expr::String(s) => {
                let id = intern_string_literal(self.string_literals, s);
                Ok((format!("@naxus.str.{id}"), ValType::String))
            }
            Expr::This => Ok((
                "%this".to_string(),
                self.current_object()
                    .map_or(ValType::Native, ValType::Object),
            )),
            Expr::ArrayLit { elements } => self.array_literal(elements),
            Expr::Variable { name, span: _ } => {
                if self.param_names.contains_key(name) {
                    if name == "this" {
                        return Ok(("%this".to_string(), ValType::Native));
                    }
                    if let Some(ty) = self.param_val_types.get(name) {
                        return match ty {
                            ValType::Array { .. }
                            | ValType::View(_)
                            | ValType::Ref(_)
                            | ValType::MutRef(_)
                            | ValType::Ptr(_)
                            | ValType::Slice(_)
                            | ValType::Struct(_)
                            | ValType::Error
                            | ValType::Native
                            | ValType::CStr
                            | ValType::CBytes
                            | ValType::CStrArray
                            | ValType::NativeHandle(_)
                            | ValType::ClassInstance(_)
                            | ValType::Object(_) => Ok((format!("%{name}"), ty.clone())),
                            ValType::Double => Ok((format!("%{name}"), ValType::Double)),
                            ValType::Tag(_) | ValType::Int | ValType::Number(_) => {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::Bool => Ok((format!("%{name}"), ValType::Bool)),
                            ValType::String | ValType::Decimal => {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::MapInstance { .. } | ValType::ListInstance { .. } => {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::PgConnectionInstance => Ok((format!("%{name}"), ty.clone())),
                            ValType::Nullable(inner)
                                if matches!(inner.as_ref(), ValType::String | ValType::Decimal) =>
                            {
                                Ok((format!("%{name}"), ty.clone()))
                            }
                            ValType::Nullable(inner) => match inner.as_ref() {
                                ValType::Int
                                | ValType::Double
                                | ValType::Number(_)
                                | ValType::Bool => Ok((format!("%{name}"), ty.clone())),
                                _ => {
                                    Err("メソッド仮引数の nullable struct は未対応です".to_string())
                                }
                            },
                            ValType::AnonStruct(_) | ValType::Void => {
                                Err("メソッド仮引数に匿名 struct / void は使えません".to_string())
                            }
                        };
                    }
                    return Ok((format!("%{name}"), ValType::Double));
                }
                if let Some((ptr, ty)) = self.local_allocas.get(name).cloned() {
                    let ptr = self.resume_pointer(ptr);
                    match ty {
                        ValType::Array { .. }
                        | ValType::View(_)
                        | ValType::Ref(_)
                        | ValType::MutRef(_)
                        | ValType::Ptr(_)
                        | ValType::Slice(_)
                        | ValType::Struct(_)
                        | ValType::Object(_)
                        | ValType::MapInstance { .. }
                        | ValType::ListInstance { .. }
                        | ValType::PgConnectionInstance => Ok((ptr, ty)),
                        ValType::Nullable(inner) => Ok((
                            self.load_nullable_local(&ptr, &inner),
                            inner.as_ref().clone(),
                        )),
                        _ => Ok((self.load_local(&ptr, &ty), ty)),
                    }
                } else {
                    Err(format!("未定義の変数です: {name}"))
                }
            }
            Expr::Index { object, index } => collection::emit_list_index(self, object, index),
            Expr::IndexAssign {
                object,
                index,
                value,
            } => {
                collection::emit_index_assign(self, object, index, value)?;
                Ok(("0".into(), ValType::Void))
            }
            Expr::Field { object, field } => {
                if let Expr::Index { object, index } = object.as_ref() {
                    return collection::try_indexed_field(self, object, index, field);
                }
                if matches!(object.as_ref(), Expr::This) && self.current_object().is_some() {
                    return self.emit_object_field(field);
                }
                let (obj, obj_ty) = self.emit_expr(object)?;
                if let ValType::View(n) = &obj_ty {
                    return self.view_field(&obj, n, field);
                }
                let obj_ty = match obj_ty {
                    ValType::Ref(t) | ValType::MutRef(t) => *t,
                    t => t,
                };
                if let ValType::Struct(struct_name) = obj_ty {
                    return self.emit_struct_field_load(&struct_name, &obj, field);
                }
                if let ValType::ClassInstance(class_name) = obj_ty {
                    return self.emit_class_field_load(&class_name, &obj, field);
                }
                if !matches!(object.as_ref(), Expr::This) {
                    return Err(
                        "フィールドアクセスは struct / class 変数または this を想定しています"
                            .to_string(),
                    );
                }
                let (ptr, val_ty) = self.emit_field_ptr(object, field)?;
                Ok((ptr, val_ty))
            }
            Expr::StructLit { type_name, fields } => self.emit_struct_lit(type_name, fields),
            Expr::AnonStructLit { .. } => {
                Err("匿名 struct は単独ではコード生成できません".to_string())
            }
            Expr::New {
                region,
                type_name,
                type_args,
                entries,
                struct_fields,
                ..
            } => {
                if self.di.is_some_and(|d| d.views.contains_key(type_name)) {
                    return self.emit_view(type_name, struct_fields);
                }
                if type_name == "Array" {
                    self.zero_array(type_args)
                } else if type_name == "List" {
                    let element_type = type_args[0].clone();
                    let suffix = cleanup::list_suffix(&element_type);
                    let ptr = self.fresh_tmp();
                    if let Some((owner, cap)) = region {
                        let arena = self.region(owner)?;
                        let di = self.di.unwrap();
                        let layout = di.layouts.get(&element_type);
                        let (stride, align) =
                            if suffix == "ptr" && !di.ownership.needs_drop(&element_type) {
                                let l = layout.ok_or("List の要素配置がありません")?;
                                (l.size, l.align)
                            } else {
                                (0, 8)
                            };
                        self.emit_line(format!("  {ptr} = call ptr @naxus_list_{suffix}_in(ptr {arena}, i64 {cap}, i64 {stride}, i64 {align})"));
                    } else {
                        self.emit_line(format!("  {ptr} = call ptr @naxus_list_{suffix}_new()"));
                    }
                    self.require_allocation(&ptr)?;
                    let ty = ValType::ListInstance {
                        element_type,
                        anon_element: None,
                    };
                    self.own_temp(&ptr, &ty);
                    Ok((ptr, ty))
                } else if type_name == "Map" {
                    self.emit_new_map(
                        type_args,
                        entries,
                        region.as_ref().map(|(n, _)| self.region(n)).transpose()?,
                    )
                } else if self
                    .di
                    .is_some_and(|di| naxus_syntax::runtime_object(di, type_name).is_some())
                {
                    self.emit_new_object(
                        type_name,
                        struct_fields,
                        region.as_ref().map(|(n, _)| self.region(n)).transpose()?,
                    )
                } else {
                    let inst = self.resolve_struct_inst_name(type_name, type_args)?;
                    self.emit_struct_lit(&inst, struct_fields)
                }
            }
            Expr::MethodCall {
                receiver,
                method,
                type_args,
                args,
                span: _,
            } => {
                if let Some(v) = self.pool_operation(receiver, method, args)? {
                    return Ok(v);
                }
                if matches!(receiver.as_ref(),Expr::Variable{name,..} if name=="#layout") {
                    let n = naxus_syntax::layout::query(
                        self.di.ok_or("型情報がありません")?,
                        &mut HashMap::new(),
                        method,
                        type_args,
                        args,
                    )?;
                    return Ok((n.to_string(), ValType::Int));
                }
                if matches!(
                    receiver.as_ref(),
                    Expr::ArrayLit { .. }
                        | Expr::New { .. }
                        | Expr::String(_)
                        | Expr::Binary { .. }
                        | Expr::Index { .. }
                        | Expr::Ternary { .. }
                ) && (method == "slice" || naxus_syntax::StringMethod::named(method).is_some())
                {
                    let (p, ty) = self.emit_expr(receiver)?;
                    if matches!(ty, ValType::Array { .. } | ValType::Slice(_)) {
                        return self.sequence_method(&p, &ty, method, args);
                    }
                    if let ValType::Object(owner) = ty {
                        return self.emit_instance_call(p, owner, method, args);
                    }
                    return self.string_method(&p, method, args);
                }
                if matches!(method.as_str(), "divide" | "round")
                    && let Some(mode) = args.last().and_then(naxus_syntax::rounding_mode)
                {
                    let (lhs, ty) = self.emit_expr(receiver)?;
                    if ty != ValType::Decimal {
                        return Err("decimal の丸めには decimal 型が必要です".into());
                    }
                    let (rhs, scale) = if method == "divide" {
                        (self.emit_expr(&args[0])?.0, &args[1])
                    } else {
                        (self.decimal_const("1"), &args[0])
                    };
                    let places = self.emit_expr(scale)?.0;
                    return self.decimal_calc("/", &lhs, &rhs, &places, mode);
                }
                let scoped_receiver = self.scoped_receiver(receiver)?;
                if scoped_receiver.is_none() && matches!(receiver.as_ref(), Expr::MethodCall { .. })
                {
                    if let Some(r) = self.try_emit_generic_factory(expr) {
                        return r;
                    }
                    if let Some(r) = self.try_emit_const_query(expr) {
                        return r;
                    }
                }
                if let Expr::Variable { name, .. } = receiver.as_ref() {
                    if name == "Json" && method == "encode" {
                        return self.emit_json_encode(&args[0]);
                    }
                    if name == "Json" && method == "decode" {
                        return self.emit_json_decode(type_args, args);
                    }
                    if name == "Json" && method == "peekDecodeOk" {
                        return self.emit_json_peek_decode_ok();
                    }
                    if name == "console" && method == "log" {
                        return self.emit_console_log(args);
                    }
                    if name == "console" {
                        return Err(format!(
                            "console.{method} は未対応です。組み込みは console.log(...) のみです（import 不要）"
                        ));
                    }
                    if name == "Http" && method == "serve" {
                        return self.emit_http_serve(args);
                    }
                    if name == "Http" && method == "parseQuery" {
                        return self.emit_http_parse_query(args);
                    }
                    if name == "Http" && method == "get" {
                        return self.emit_http_get(args);
                    }
                    if name == "Http" {
                        return Err(format!(
                            "Http.{method} は未対応です。組み込みは Http.serve / Http.parseQuery / Http.get です（import 不要）"
                        ));
                    }
                    if name == "PgConnection" {
                        if method == "open" {
                            return self.emit_pg_connection_open(args);
                        }
                        return Err(format!(
                            "PgConnection.{method} は未対応です。組み込みは PgConnection.open のみです"
                        ));
                    }
                    if name == "Kv" {
                        return match method.as_str() {
                            "set" => self.emit_kv_set(args),
                            "get" => self.emit_kv_get(args),
                            "del" => self.emit_kv_del(args),
                            _ => Err(format!(
                                "Kv.{method} は未対応です。組み込みは Kv.set / Kv.get / Kv.del のみです（import 不要）"
                            )),
                        };
                    }
                    if matches!(
                        self.param_val_types
                            .get(name)
                            .or_else(|| self.local_allocas.get(name).map(|(_, t)| t)),
                        Some(ValType::Array { .. } | ValType::Slice(_))
                    ) {
                        let (p, ty) = self.emit_expr(receiver)?;
                        return self.sequence_method(&p, &ty, method, args);
                    }
                    if let Some(ValType::Ref(t) | ValType::MutRef(t)) = self
                        .param_val_types
                        .get(name)
                        .or_else(|| self.local_allocas.get(name).map(|(_, t)| t))
                    {
                        let t = t.as_ref().clone();
                        let (p, _) = self.emit_expr(receiver)?;
                        if t == ValType::String {
                            let v = self.load_local(&p, &t);
                            return self.string_method(&v, method, args);
                        }
                        return self.sequence_method(&p, &t, method, args);
                    }
                    if self.param_val_types.get(name) == Some(&ValType::String)
                        || self
                            .local_allocas
                            .get(name)
                            .is_some_and(|(_, ty)| *ty == ValType::String)
                    {
                        let (p, _) = self.emit_expr(receiver)?;
                        return self.string_method(&p, method, args);
                    }
                    if let Some(ty) = self.param_val_types.get(name) {
                        if let Some(elem) = list_element_type_name(ty) {
                            return self.emit_user_list_method(
                                format!("%{name}"),
                                method,
                                args,
                                &elem,
                            );
                        }
                        if let Some(vt) = map_value_type_name(ty) {
                            return self.emit_user_map_method(
                                format!("%{name}"),
                                method,
                                args,
                                &vt,
                            );
                        }
                    }
                    if let Some((recv_ptr, ValType::MapInstance { value_type, .. })) =
                        self.local_allocas.get(name).cloned()
                    {
                        let recv_ptr = self.resume_pointer(recv_ptr);
                        return self.emit_user_map_method(recv_ptr, method, args, &value_type);
                    }
                    if let Some((recv_ptr, ValType::ListInstance { element_type, .. })) =
                        self.local_allocas.get(name).cloned()
                    {
                        let recv_ptr = self.resume_pointer(recv_ptr);
                        return self.emit_user_list_method(recv_ptr, method, args, &element_type);
                    }
                    if let Some((recv_ptr, ValType::PgConnectionInstance)) =
                        self.local_allocas.get(name).cloned()
                    {
                        return self.emit_user_pg_connection_method(recv_ptr, method, args);
                    }
                    if self.param_val_types.get(name) == Some(&ValType::PgConnectionInstance) {
                        return self.emit_user_pg_connection_method(
                            format!("%{name}"),
                            method,
                            args,
                        );
                    }
                    if let Some(ValType::Object(owner)) = self.param_val_types.get(name).cloned() {
                        return self.emit_instance_call(format!("%{name}"), owner, method, args);
                    }
                    if let Some((recv, ValType::Object(owner))) =
                        self.local_allocas.get(name).cloned()
                    {
                        let recv = self.resume_pointer(recv);
                        return self.emit_instance_call(recv, owner, method, args);
                    }
                    return Err(format!("未定義の変数です: {name}"));
                }
                if let Expr::Field { object, field } = receiver.as_ref() {
                    if matches!(object.as_ref(), Expr::This) && self.current_object().is_some() {
                        let (recv, fty) = self.emit_object_field(field)?;
                        if matches!(fty, ValType::Array { .. } | ValType::Slice(_)) {
                            return self.sequence_method(&recv, &fty, method, args);
                        }
                        if fty == ValType::String {
                            return self.string_method(&recv, method, args);
                        }
                        if let Some(elem) = list_element_type_name(&fty) {
                            return self.emit_user_list_method(recv, method, args, &elem);
                        }
                        if let Some(vt) = map_value_type_name(&fty) {
                            return self.emit_user_map_method(recv, method, args, &vt);
                        }
                        return match fty {
                            ValType::Object(owner) | ValType::ClassInstance(owner) => {
                                self.emit_instance_call(recv, owner, method, args)
                            }
                            _ => Err(format!("this.{field} にメソッドはありません")),
                        };
                    }
                    let (obj, obj_ty) = self.emit_expr(object)?;
                    if let ValType::View(n) = &obj_ty {
                        let (p, t) = self.view_field(&obj, n, field)?;
                        match t {
                            ValType::Slice(_) => return self.sequence_method(&p, &t, method, args),
                            ValType::Ref(t) if *t == ValType::String => {
                                let s = self.load_local(&p, &t);
                                return self.string_method(&s, method, args);
                            }
                            ValType::Ref(t) if matches!(*t, ValType::Array { .. }) => {
                                return self.sequence_method(&p, &t, method, args);
                            }
                            _ => return Err("view フィールドのメソッドがありません".into()),
                        }
                    }
                    let obj_ty = match obj_ty {
                        ValType::Ref(t) | ValType::MutRef(t) => *t,
                        t => t,
                    };
                    if let ValType::Struct(struct_name) = obj_ty {
                        let (recv, fty) = self.emit_struct_field_load(&struct_name, &obj, field)?;
                        if matches!(fty, ValType::Array { .. } | ValType::Slice(_)) {
                            return self.sequence_method(&recv, &fty, method, args);
                        }
                        if fty == ValType::String {
                            return self.string_method(&recv, method, args);
                        }
                        if let Some(elem) = list_element_type_name(&fty) {
                            return self.emit_user_list_method(recv, method, args, &elem);
                        }
                        if let Some(vt) = map_value_type_name(&fty) {
                            return self.emit_user_map_method(recv, method, args, &vt);
                        }
                    }
                }
                let (recv_ptr, recv_class) = match receiver.as_ref() {
                    Expr::MethodCall { .. } => {
                        if let Some(resolved) = scoped_receiver {
                            resolved
                        } else {
                            let (p, ty) = self.emit_expr(receiver)?;
                            if matches!(ty, ValType::Array { .. } | ValType::Slice(_)) {
                                return self.sequence_method(&p, &ty, method, args);
                            }
                            if let ValType::Ref(t) | ValType::MutRef(t) = &ty {
                                if **t == ValType::String {
                                    let text = self.load_local(&p, t);
                                    return self.string_method(&text, method, args);
                                }
                                if matches!(**t, ValType::Array { .. }) {
                                    return self.sequence_method(&p, t, method, args);
                                }
                            }
                            if ty == ValType::String {
                                return self.string_method(&p, method, args);
                            }
                            if let Some(elem)=list_element_type_name(&ty){return self.emit_user_list_method(p,method,args,&elem);}
                            if let Some(vt)=map_value_type_name(&ty){return self.emit_user_map_method(p,method,args,&vt);}
                            if let ValType::Object(owner) = ty {
                                return self.emit_instance_call(p, owner, method, args);
                            }
                            let ValType::ClassInstance(c) = ty else {
                                return Err(
                                    "メソッドチェインの受け手はクラスインスタンスである必要があります"
                                        .to_string(),
                                );
                            };
                            (p, c)
                        }
                    }
                    Expr::This => {
                        let class_name = self
                            .method_ctx
                            .as_ref()
                            .ok_or_else(|| {
                                "メソッド呼び出しはクラスメソッド内のみです".to_string()
                            })?
                            .class_name
                            .clone();
                        ("%this".to_string(), class_name)
                    }
                    Expr::Field { object, field } => {
                        let (p, ty) = self.emit_field_ptr(object, field)?;
                        let ValType::ClassInstance(c) = ty else {
                            return Err(
                                "this.フィールド はクラス型である必要があります（メソッド呼び出し用）"
                                    .to_string(),
                            );
                        };
                        (p, c)
                    }
                    _ => match self.emit_expr(receiver)? {
                        (p, ValType::Object(owner)) => (p, owner),
                        _ => return Err(
                            "メソッド呼び出しのレシーバが不正です（this または this.フィールド.method() を想定）"
                                .to_string(),
                        ),
                    },
                };
                self.emit_instance_call(recv_ptr, recv_class, method, args)
            }
            Expr::Binary { op, left, right } => self.emit_binary(op, left, right),
            Expr::Ternary {
                cond,
                then_expr,
                else_expr,
            } => self.emit_ternary(cond, then_expr, else_expr),
            Expr::Call { callee, args } if matches!(callee.as_str(), "decimal" | "#decimal") => {
                self.decimal_cast(callee, &args[0])
            }
            Expr::Call { callee, args }
                if Numeric::named(callee).is_some()
                    || matches!(callee.as_str(), "#neg" | "#not") =>
            {
                self.numeric_call(callee, &args[0])
            }
            Expr::Call { callee, args } if naxus_syntax::reference_operation(callee) => {
                self.reference_op(callee, args)
            }
            Expr::Call { callee, args } if callee == "cByteAt" => {
                let (data, _) = self.emit_expr(&args[0])?;
                let (i, _) = self.emit_expr(&args[1])?;
                let p = self.fresh_tmp();
                let byte = self.fresh_tmp();
                self.emit_line(format!("  {p} = getelementptr i8, ptr {data}, i64 {i}"));
                self.emit_line(format!("  {byte} = load i8, ptr {p}, align 1"));
                Ok((byte, Numeric::U8.ty()))
            }
            Expr::Call { callee, args }
                if matches!(callee.as_str(), "cCopy" | "cCopyOwned" | "cCopyBytes") =>
            {
                self.c_copy(args)
            }
            Expr::Call { callee, args } => self.emit_extern_call(callee, args),
            Expr::Assign { name, value } => self.emit_assign(name, value),
        }
    }

    fn emit_assign(&mut self, name: &str, value: &Expr) -> Result<(String, ValType), String> {
        if name == "this" {
            return Err("this への代入はできません".to_string());
        }
        if self.param_names.contains_key(name) && !self.local_allocas.contains_key(name) {
            return Err("引数への代入はできません".to_string());
        }
        let (ptr, ty) = self.local_allocas.get(name).cloned().ok_or_else(|| {
            format!("代入先の変数がありません（先に let {name} = … で宣言してください）")
        })?;
        let (v, vt) = self.emit_expr(value)?;
        if vt != ty {
            return Err(format!("変数 {name} への代入の型が一致しません"));
        }
        if matches!(ty, ValType::String | ValType::Decimal) {
            // Keep the previous value alive through the entire expression,
            // including earlier arguments and self-assignment.
            let old = self.load_local(&ptr, &ty);
            self.own_temp(&old, &ty);
            let new = self.owned_string(&v);
            self.emit_line(format!("  store ptr {new}, ptr {ptr}, align 8"));
            return Ok((new, vt));
        }
        if matches!(
            ty,
            ValType::Struct(_) | ValType::MapInstance { .. } | ValType::ListInstance { .. }
        ) {
            return Err("所有値の再代入には対応していません".into());
        }
        self.store_val(&ptr, ty, &v)?;
        Ok((v, vt))
    }
}
pub(super) fn emit_builtin_map_method(
    di: &ResolvedDi,
    method: &naxus_syntax::ast::MethodDecl,
) -> Result<String, String> {
    let return_type = method_return_type(di, "Map", &method.name).map_err(|d| d.to_string())?;
    let param_types = method_param_types(di, method).map_err(|d| d.to_string())?;
    let ret_llvm = llvm_val_type(&return_type);
    let sym = method_symbol("Map", &method.name);
    let mut s = format!("define {ret_llvm} @{sym}(ptr %this");
    for p in &method.params {
        let ty = param_types
            .get(&p.name)
            .ok_or_else(|| format!("内部エラー: 仮引数型がありません: {}", p.name))?;
        let llvm = llvm_val_type(ty);
        s.push_str(&format!(", {llvm} %{}", p.name));
    }
    s.push_str(") {\nentry:\n");
    match method.name.as_str() {
        "setString" => {
            s.push_str("  call double @naxus_map_set_string(ptr %this, ptr %key, ptr %v)\n");
            s.push_str("  ret double 0.0\n");
        }
        "getString" => {
            s.push_str("  %raw = call ptr @naxus_map_get_string(ptr %this, ptr %key)\n");
            s.push_str("  %dup = call ptr @naxus_string_dup(ptr %raw)\n  ret ptr %dup\n");
        }
        "setPoint" => {
            s.push_str("  call double @naxus_map_set_point(ptr %this, ptr %key, ptr %p)\n");
            s.push_str("  ret double 0.0\n");
        }
        "getPointInto" => {
            s.push_str("  call double @naxus_map_get_point_into(ptr %this, ptr %key, ptr %dest)\n");
            s.push_str("  ret double 0.0\n");
        }
        "getInt" => {
            s.push_str("  %n = call i64 @naxus_map_get_int(ptr %this, ptr %key)\n");
            s.push_str("  ret i64 %n\n");
        }
        other => {
            return Err(format!("組み込み Map.{other} は未実装です"));
        }
    }
    s.push_str("}\n");
    Ok(s)
}

pub(super) fn format_float(n: f64) -> String {
    if !n.is_finite() {
        return "0.000000e+00".to_string();
    }
    let s = format!("{:.6e}", n);
    let (mant, exp) = s.split_once('e').unwrap_or((&s, "0"));
    let sign = if exp.starts_with('-') { "" } else { "+" };
    format!("{mant}e{sign}{exp}")
}
