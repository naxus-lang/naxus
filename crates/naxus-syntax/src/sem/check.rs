//! 意味解析（プリミティブ: `double` / `int` / `boolean` / `string`）。

use std::collections::{HashMap, HashSet};

use crate::ast::{Block, ClassDecl, Expr, MethodDecl, Stmt};
use crate::di::ResolvedDi;
use crate::diagnostic::Diagnostic;
use crate::sem::builtin::{LIST_BUILTIN, MAP_BUILTIN, PG_CONNECTION_BUILTIN};
use crate::sem::ownership::{check_expr_uses_locals, check_return_ownership};
use crate::sem::types::{
    entry_run_return_type, infer_expr, infer_method_return, is_primitive_type, is_private_double,
    list_element_type_name, map_value_type_name, method_param_types, scope_binding_key, struct_field_val_type,
    MethodTypes, ValType,
};

const ALLOWED_BINOPS: &[&str] = &["+", "-", "*", "/", "<", ">", "<=", ">=", "==", "!="];

pub fn check(di: &mut ResolvedDi) -> Result<(), Diagnostic> {
    crate::sem::pg_query::check_template(di)?;
    let class_names: Vec<String> = di
        .classes
        .keys()
        .filter(|name| {
            **name != MAP_BUILTIN
                && **name != LIST_BUILTIN
                && **name != PG_CONNECTION_BUILTIN
        })
        .cloned()
        .collect();
    for class_name in class_names {
        let class = di
            .classes
            .get(&class_name)
            .expect("class name from keys")
            .clone();
        for method in class.methods.iter() {
            if crate::sem::pg_query::is_compile_time_pg_chain_method(di, &class.name, &method.name) {
                continue; // Checked together by check_template, including non-DI methods.
            }
            let where_at = format!("class {}.{}()", class.name, method.name);
            let param_types = method_param_types(di, method)?;
            let mut projection_structs = HashMap::new();
            {
                let mut ctx = MethodCheck {
                    class: &class,
                    di,
                    params: method_param_set(method),
                    param_types,
                    locals: HashSet::new(),
                    local_types: HashMap::new(),
                    moved_locals: HashSet::new(),
                    in_callback: false,
                    projection_structs: &mut projection_structs,
                };
                check_block(&mut ctx, &method.body, &where_at)?;
            }
            di.structs.extend(projection_structs);
            infer_method_return(di, &class, method)?;
        }
    }
    entry_run_return_type(di)?;
    Ok(())
}

struct MethodCheck<'a> {
    class: &'a ClassDecl,
    di: &'a mut ResolvedDi,
    params: HashSet<String>,
    param_types: HashMap<String, ValType>,
    locals: HashSet<String>,
    local_types: HashMap<String, ValType>,
    moved_locals: HashSet<String>,
    in_callback: bool,
    projection_structs: &'a mut HashMap<String, crate::ast::StructDecl>,
}

fn method_param_set(method: &MethodDecl) -> HashSet<String> {
    let mut s = HashSet::new();
    s.insert("this".to_string());
    for p in &method.params {
        s.insert(p.name.clone());
    }
    s
}


fn check_block(ctx: &mut MethodCheck<'_>, block: &Block, where_at: &str) -> Result<(), Diagnostic> {
    for stmt in &block.stmts {
        check_stmt(ctx, stmt, where_at)?;
    }
    Ok(())
}

impl MethodCheck<'_> {
    fn types_ctx(&mut self) -> MethodTypes<'_> {
        MethodTypes {
            class: self.class,
            di: self.di,
            extra_structs: self.projection_structs,
            params: self.param_types.clone(),
            locals: self.local_types.clone(),
        }
    }
}

fn check_stmt(ctx: &mut MethodCheck<'_>, stmt: &Stmt, where_at: &str) -> Result<(), Diagnostic> {
    match stmt {
        Stmt::Let { name, type_ann, init } => {
            if name == "this" {
                return Err(err(where_at, "this は let で宣言できません"));
            }
            if ctx.params.contains(name) || ctx.locals.contains(name) {
                return Err(err(where_at, format!("変数 {name} はすでに宣言されています")));
            }
            let resolved_ann = if let Some(tr) = type_ann {
                Some(
                    crate::sem::types::resolve_type_ref(ctx.di, tr)
                        .map_err(|d| err(where_at, d.message))?,
                )
            } else {
                None
            };
            if let Some(init) = init {
                check_expr_uses_locals(init, where_at, &ctx.moved_locals)?;
                check_expr(ctx, init, where_at)?;
            }
            let mut tcx = ctx.types_ctx();
            let ty = if let Some(ann) = resolved_ann {
                if let Some(init) = init {
                    let got = infer_expr(&mut tcx, init, where_at)?;
                    if !crate::sem::types::val_types_assignable(ctx.di, &ann, &got) {
                        return Err(err(
                            where_at,
                            format!(
                                "型注釈 {} と式の型 {} が一致しません",
                                crate::sem::types::format_val_type(&ann),
                                crate::sem::types::format_val_type(&got)
                            ),
                        ));
                    }
                }
                ann
            } else if let Some(init) = init {
                infer_expr(&mut tcx, init, where_at)?
            } else {
                ValType::Double
            };
            ctx.locals.insert(name.clone());
            ctx.local_types.insert(name.clone(), ty);
            ctx.moved_locals.remove(name);
        }
        Stmt::Return(expr) => {
            if ctx.in_callback {
                return Err(err(where_at, "withScope コールバック内では return できません"));
            }
            check_expr_uses_locals(expr, where_at, &ctx.moved_locals)?;
            // A private double is copied, unlike a borrowed ctor dependency.
            if !matches!(expr, Expr::Field { object, field }
                if matches!(object.as_ref(), Expr::This) && is_private_double(ctx.class, field))
            {
                let mut oc = crate::sem::ownership::OwnershipCtx {
                    class: ctx.class,
                    di: ctx.di,
                    params: &ctx.params,
                    locals: &ctx.locals,
                    local_types: &ctx.local_types,
                    param_types: &ctx.param_types,
                    projection_structs: ctx.projection_structs,
                };
                check_return_ownership(&mut oc, expr, where_at, &mut ctx.moved_locals)?;
            }
            check_expr(ctx, expr, where_at)?;
        }
        Stmt::SetField { field, value } => {
            let expected = match crate::sem::types::private_field_type(ctx.class, field) {
                Some("double") => ValType::Double,
                Some("native") if matches!(value, Expr::Null) => return Ok(()),
                Some("native") => ValType::Native,
                _ => return Err(err(where_at, format!(
                    "this.{field} への代入は private double / native フィールドのみです（コンストラクタ依存は変更できません）"
                ))),
            };
            check_expr_uses_locals(value, where_at, &ctx.moved_locals)?;
            check_expr(ctx, value, where_at)?;
            if infer_expr(&mut ctx.types_ctx(), value, where_at)? != expected {
                return Err(err(where_at, format!("this.{field} への代入には {expected:?} の値が必要です")));
            }
        }
        Stmt::WithScope { field, scope, binding, body } => {
            if !ctx.class.ctor_params.iter().any(|p| p.name == *field && p.type_name == "AppScope")
                || ctx.class.instance_fields.iter().any(|f| f.name == *field)
            {
                return Err(err(where_at, format!("this.{field}.withScope の受け手には AppScope を注入してください")));
            }
            if !ctx.di.classes.contains_key(scope)
                || matches!(scope.as_str(), MAP_BUILTIN | LIST_BUILTIN | PG_CONNECTION_BUILTIN)
            {
                return Err(err(where_at, format!("withScope: スコープの class `{scope}` がありません")));
            }
            if ctx.params.contains(binding) || ctx.local_types.contains_key(binding) {
                return Err(err(where_at, format!("スコープ引数 `{binding}` は宣言済みの変数と同名です")));
            }
            // Share DI metadata and the captured values' types, not declarations.
            let mut child = MethodCheck {
                class: ctx.class,
                di: ctx.di,
                params: ctx.params.clone(),
                param_types: ctx.param_types.clone(),
                locals: ctx.locals.clone(),
                local_types: ctx.local_types.clone(),
                moved_locals: ctx.moved_locals.clone(),
                in_callback: true,
                projection_structs: ctx.projection_structs,
            };
            child.locals.insert(binding.clone());
            child.local_types.insert(scope_binding_key(binding), ValType::ClassInstance(scope.clone()));
            check_block(&mut child, body, where_at)?;
        }
        Stmt::Expr(expr) => {
            check_expr_uses_locals(expr, where_at, &ctx.moved_locals)?;
            check_expr(ctx, expr, where_at)?;
        }
        Stmt::If {
            cond,
            then_branch,
            else_branch,
        } => {
            infer_expr(&mut ctx.types_ctx(), cond, where_at)?;
            check_block(ctx, then_branch, where_at)?;
            if let Some(eb) = else_branch {
                check_block(ctx, eb, where_at)?;
            }
        }
        Stmt::For {
            init,
            cond,
            step,
            body,
        } => {
            if let Some(init) = init {
                check_stmt(ctx, init, where_at)?;
            }
            if let Some(c) = cond {
                infer_expr(&mut ctx.types_ctx(), c, where_at)?;
            }
            check_block(ctx, body, where_at)?;
            if let Some(s) = step {
                infer_expr(&mut ctx.types_ctx(), s, where_at)?;
            }
        }
        Stmt::Block(b) => check_block(ctx, b, where_at)?,
    }
    Ok(())
}

fn check_expr(ctx: &mut MethodCheck<'_>, expr: &Expr, where_at: &str) -> Result<(), Diagnostic> {
    if let Expr::Binary { op, .. } = expr {
        if !ALLOWED_BINOPS.contains(&op.as_str()) {
            return Err(err(where_at, "未対応の二項演算子です"));
        }
    }
    if let Expr::MethodCall {
        receiver,
        method,
        type_args: _,
        args,
        span,
    } = expr
    {
        if let Expr::Variable { name, .. } = receiver.as_ref() {
            if name == "console"
                || name == "Http"
                || name == "Kv"
                || name == "Json"
                || name == PG_CONNECTION_BUILTIN
            {
                infer_expr(&mut ctx.types_ctx(), expr, where_at)?;
                return Ok(());
            }
            if matches!(
                ctx.local_types.get(name),
                Some(ValType::MapInstance { .. } | ValType::ListInstance { .. })
            ) || matches!(
                ctx.local_types.get(name).or_else(|| ctx.param_types.get(name)),
                Some(ValType::PgConnectionInstance)
            ) {
                infer_expr(&mut ctx.types_ctx(), expr, where_at)?;
                return Ok(());
            }
        }
        if matches!(receiver.as_ref(), Expr::MethodCall { .. }) {
            infer_expr(&mut ctx.types_ctx(), expr, where_at)?;
            return Ok(());
        }
        if let Expr::Field { object, field } = receiver.as_ref() {
            if let Expr::Variable { name, .. } = object.as_ref() {
                let struct_ty = ctx
                    .local_types
                    .get(name)
                    .or_else(|| ctx.param_types.get(name));
                if let Some(ValType::Struct(struct_name)) = struct_ty {
                    if let Ok(fty) = struct_field_val_type(ctx.di, struct_name, field) {
                        if list_element_type_name(&fty).is_some()
                            || map_value_type_name(&fty).is_some()
                        {
                            infer_expr(&mut ctx.types_ctx(), expr, where_at)?;
                            return Ok(());
                        }
                    }
                }
            }
        }
        let (field_name, recv_class) = match receiver.as_ref() {
            Expr::This => (String::new(), ctx.class.name.clone()),
            Expr::Field { object, field } => {
                if !matches!(object.as_ref(), Expr::This) {
                    return Err(err(
                        where_at,
                        "メソッド呼び出しは this.フィールド.method() を想定しています",
                    ));
                }
                let fields: HashMap<_, _> = ctx
                    .class
                    .ctor_params
                    .iter()
                    .map(|p| (p.name.as_str(), p.type_name.as_str()))
                    .collect();
                let ty = *fields
                    .get(field.as_str())
                    .ok_or_else(|| err(where_at, format!("未知のフィールドです: {field}")))?;
                if is_primitive_type(ty) {
                    return Err(err(
                        where_at,
                        format!("this.{field} はクラス型ではないためメソッドを呼べません"),
                    ));
                }
                (field.clone(), ty.to_string())
            }
            _ => {
                return Err(err(
                    where_at,
                    "メソッド呼び出しのレシーバが不正です（this.フィールド.method() を想定）",
                ));
            }
        };
        let Some(m) = ctx
            .di
            .classes
            .get(&recv_class)
            .and_then(|c| c.methods.iter().find(|m| m.name == *method))
        else {
            return Err(span_diag(
                span,
                format!(
                    "class {recv_class} にメソッド {method} がありません（this.{field_name}.{method}）"
                ),
            ));
        };
        crate::sem::types::validate_method_arg_count(m, args.len())
            .map_err(|d| span_diag(span, d.message))?;
    }
    if let Expr::Assign { name, value } = expr {
        if name == "this" {
            return Err(err(where_at, "this への代入はできません"));
        }
        if ctx.params.contains(name) && !ctx.locals.contains(name) {
            return Err(err(where_at, "引数への代入はできません"));
        }
        if !ctx.locals.contains(name) {
            return Err(err(
                where_at,
                format!("代入先の変数がありません（先に let {name} = … で宣言してください）"),
            ));
        }
        let vt = infer_expr(&mut ctx.types_ctx(), value, where_at)?;
        if ctx.local_types.get(name) != Some(&vt) {
            return Err(err(
                where_at,
                format!("変数 {name} への代入の型が一致しません"),
            ));
        }
        ctx.moved_locals.remove(name);
        return Ok(());
    }
    if let Expr::Variable { name, span } = expr {
        if ctx.moved_locals.contains(name) {
            return Err(span_diag(
                span,
                format!(
                    "変数 `{name}` は所有権が移動済みのため参照できません（`return` で非コピー型を返した後など）"
                ),
            ));
        }
        if !ctx.params.contains(name) && !ctx.locals.contains(name) {
            let is_table_handle = crate::sem::pg_query::resolve_table_handle_type(
                &ctx.di.decorator_artifacts.table_catalog,
                name,
            )
            .is_some();
            if !is_table_handle {
                return Err(span_diag(
                    span,
                    format!("未定義の変数です: {name}（{where_at}）"),
                ));
            }
        }
    }
    infer_expr(&mut ctx.types_ctx(), expr, where_at)?;
    Ok(())
}

fn err(where_at: &str, message: impl Into<String>) -> Diagnostic {
    Diagnostic::new(format!("{}: {}", where_at, message.into()))
}

fn span_diag(span: &Option<crate::ast::SourceSpan>, message: impl Into<String>) -> Diagnostic {
    let mut d = Diagnostic::new(message);
    if let Some(s) = span {
        d = d.at(*s);
    }
    d
}