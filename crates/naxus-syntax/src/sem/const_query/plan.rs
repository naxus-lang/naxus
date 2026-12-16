//! Walk a query call chain of any length and fold it to SQL plus a row struct.
//! The chain is factory, then the projection method, then the terminal method.
//! It is not a fixed three-deep pattern match.

use std::collections::HashMap;

use crate::ast::{ClassDecl, DeclKind, Expr, MethodDecl, Stmt, StructField};
use crate::di::ResolvedDi;
use crate::sem::const_query::column_list::parse_projection_args;
use crate::sem::const_query::template::descriptor;
use crate::sem::generics::anonymous_struct_name;
use crate::sem::types::{json_list_element, private_field_type};

#[derive(Debug, Clone)]
pub struct ConstQueryPlan<'a> {
    pub returns_text: bool,
    pub direct: bool,
    pub owner_type: String,
    pub sql: String,
    pub row_struct: String,
    pub(super) fields: Vec<StructField>,
    /// The ordinary method that stays at runtime. Its body is not evaluated.
    pub call_receiver: Option<&'a Expr>,
    pub call_method: &'a str,
}

impl ConstQueryPlan<'_> {
    pub fn executor(&self) -> String {
        if self.direct {
            super::super::specialize::projection(
                &self.owner_type,
                self.call_method,
                &self.row_struct,
            )
            .symbol()
        } else {
            self.call_method.into()
        }
    }
}

struct Step<'a> {
    method: &'a str,
    args: &'a [Expr],
    type_args: &'a [String],
}

pub fn plan_const_query<'a>(
    di: &'a ResolvedDi,
    caller: Option<&ClassDecl>,
    call: &'a Expr,
) -> Result<Option<ConstQueryPlan<'a>>, String> {
    // Codegen only visits calls that passed lexical binding checks.
    plan_with_bindings(di, caller, call, |_| false)
}

pub(super) fn plan_with_bindings<'a>(
    di: &'a ResolvedDi,
    caller: Option<&ClassDecl>,
    call: &'a Expr,
    shadowed: impl Fn(&str) -> bool,
) -> Result<Option<ConstQueryPlan<'a>>, String> {
    let (steps, root) = peel(call);
    if steps.len() < 2 || steps.iter().any(|step| !step.type_args.is_empty()) {
        return Ok(None);
    }
    let Expr::Field { object, field } = root else {
        return Ok(None);
    };
    if !matches!(**object, Expr::This) {
        return Ok(None);
    }
    let Some(caller) = caller else {
        return Ok(None);
    };
    let mut params = caller.ctor_params.iter().filter(|p| p.name == *field);
    let Some(param) = params.next() else {
        return Ok(None);
    };
    if caller.kind != DeclKind::Class
        || params.next().is_some()
        || caller.instance_fields.iter().any(|p| p.name == *field)
    {
        return Err(format!("クエリの接続 this.{field} を一意に解決できません"));
    }
    let Some(owner) = di.classes.get(&param.type_name) else {
        return Ok(None);
    };
    let Some(factory) = owner.methods.iter().find(|m| m.name == steps[0].method) else {
        return Ok(None);
    };
    let Some(built) = factory_object(factory) else {
        return Ok(None);
    };
    let Some(builder) = di.classes.get(built) else {
        return Ok(None);
    };
    if builder.kind != DeclKind::Object || builder.type_params.is_empty() {
        return Ok(None);
    }
    if steps[0].args.len() != factory.params.len() {
        return Err(format!("{} の引数の個数が合いません", factory.name));
    }
    let [
        Expr::Variable {
            name: table_name, ..
        },
    ] = steps[0].args
    else {
        return Err(format!(
            "{} の引数がテーブルハンドルではありません",
            factory.name
        ));
    };
    let resolve = |handle: &str| {
        let table = di
            .module_globals
            .get(handle)
            .ok_or_else(|| format!("未知のテーブルハンドルです: {handle}"))?;
        if shadowed(handle) || !di.imported_globals.contains_key(handle) {
            return Err(format!(
                "`{handle}` は import したテーブルハンドルではありません"
            ));
        }
        Ok(table)
    };
    let table = resolve(table_name)?;
    let (ident_field, _) = descriptor(di, &table.output)?;
    let mut slots = factory_slots(factory, builder)?;
    let table_field = slots
        .iter()
        .find(|(_, slot)| matches!(slot, Slot::Table))
        .map(|(name, _)| name.clone())
        .ok_or("クエリのテーブルがありません")?;
    let mut projected: Option<Vec<StructField>> = None;
    let last = steps.len() - 1;
    for step in &steps[1..last] {
        let method = builder_method(builder, step.method)?;
        projected = Some(apply_update(
            di,
            builder,
            method,
            step.args,
            table,
            &resolve,
            ident_field,
            &table_field,
            &table.name,
            &mut slots,
        )?);
    }
    let terminal = builder_method(builder, steps[last].method)?;
    if returns_this(&terminal.body) {
        return Err(format!(
            "ジェネリック object は .{}() まで同じ式で完結させてください",
            value_method(builder).unwrap_or(terminal.name.as_str())
        ));
    }
    if !steps[last].args.is_empty() {
        return Err(format!("{}() に引数は指定できません", terminal.name));
    }
    reduce_terminal(
        di,
        builder,
        terminal,
        &slots,
        ident_field,
        &table_field,
        &table.name,
        projected,
    )
}

enum Slot {
    Owner,
    Table,
    Text(String),
}

fn factory_object(method: &MethodDecl) -> Option<&str> {
    let [Stmt::Return(Expr::New { type_name, .. })] = method.body.stmts.as_slice() else {
        return None;
    };
    Some(type_name.as_str())
}

fn factory_slots(
    factory: &MethodDecl,
    builder: &ClassDecl,
) -> Result<HashMap<String, Slot>, String> {
    let [
        Stmt::Return(Expr::New {
            entries,
            struct_fields,
            field_map: None,
            ..
        }),
    ] = factory.body.stmts.as_slice()
    else {
        return Err(format!(
            "new {} の値を返してください（native はクラスではありません）",
            builder.name
        ));
    };
    if !entries.is_empty() {
        return Err(format!("{} の初期化が不正です", builder.name));
    }
    let param = factory.params.first().map(|p| p.name.as_str());
    let mut slots = HashMap::new();
    for (name, value) in struct_fields {
        let slot = match private_field_type(builder, name) {
            Some("native") => {
                return Err(format!("{} は native を保持できません", builder.name));
            }
            Some("string") => {
                let Expr::String(text) = value else {
                    return Err(format!("{}.{name} の初期値が不正です", builder.name));
                };
                Slot::Text(text.clone())
            }
            Some(_) if matches!(value, Expr::Variable { name: var, .. } if Some(var.as_str()) == param) => {
                Slot::Table
            }
            Some(_) if matches!(value, Expr::This) => Slot::Owner,
            Some(_) => {
                return Err(format!(
                    "{}.{name} には this を渡してください",
                    builder.name
                ));
            }
            None => return Err(format!("{}.{name} の初期値が不正です", builder.name)),
        };
        slots.insert(name.clone(), slot);
    }
    Ok(slots)
}

fn builder_method<'a>(builder: &'a ClassDecl, name: &str) -> Result<&'a MethodDecl, String> {
    builder
        .methods
        .iter()
        .find(|m| m.name == name)
        .ok_or_else(|| format!("{} にメソッド {name} がありません", builder.name))
}

fn returns_this(body: &crate::ast::Block) -> bool {
    matches!(body.stmts.last(), Some(Stmt::Return(Expr::This)))
}

fn value_method(builder: &ClassDecl) -> Option<&str> {
    builder
        .methods
        .iter()
        .find(|m| m.params.is_empty() && !returns_this(&m.body) && body_folds(&m.body))
        .map(|m| m.name.as_str())
}

fn body_folds(body: &crate::ast::Block) -> bool {
    fn expr_folds(expr: &Expr) -> bool {
        match expr {
            Expr::Binary { .. } | Expr::MethodCall { .. } | Expr::Call { .. } => true,
            Expr::Field { object, .. } => expr_folds(object),
            _ => false,
        }
    }
    body.stmts.iter().any(|stmt| match stmt {
        Stmt::Return(e) | Stmt::Expr(e) | Stmt::SetField { value: e, .. } => expr_folds(e),
        Stmt::Let { init: Some(e), .. } => expr_folds(e),
        _ => false,
    })
}

fn apply_update<'a>(
    di: &ResolvedDi,
    _builder: &ClassDecl,
    method: &MethodDecl,
    args: &[Expr],
    table: &crate::sem::namespace::Expansion,
    resolve: &impl Fn(&str) -> Result<&'a crate::sem::namespace::Expansion, String>,
    ident_field: &str,
    table_field: &str,
    ident_value: &str,
    slots: &mut HashMap<String, Slot>,
) -> Result<Vec<StructField>, String> {
    let Some((Stmt::Return(Expr::This), updates)) = method.body.stmts.split_last() else {
        return Err(format!("{} は this を返してください", method.name));
    };
    let variadic = method.params.iter().find(|p| p.is_variadic);
    let projected = if let Some(param) = variadic {
        let descriptor_fields = &di
            .structs
            .get(&table.descriptor)
            .ok_or_else(|| format!("テーブル `{}` の struct がありません", table.name))?
            .fields;
        let source = di
            .structs
            .get(&table.source_type)
            .ok_or_else(|| format!("`{}` の展開元の型がありません", table.name))?;
        let fields = parse_projection_args(table, descriptor_fields, &source.fields, args, resolve)
            .map_err(|e| format!("{}: {e}", method.name))?;
        Some((param.name.clone(), fields))
    } else {
        None
    };
    let names: Vec<String> = projected
        .as_ref()
        .map(|(_, fields)| fields.iter().map(|f| f.name.clone()).collect())
        .unwrap_or_default();
    for stmt in updates {
        let Stmt::SetField { field, value } = stmt else {
            return Err(format!(
                "{} はコンパイル時のフィールド代入のみ対応しています",
                method.name
            ));
        };
        let text = fold_text(
            value,
            slots,
            &HashMap::new(),
            ident_field,
            table_field,
            ident_value,
            variadic.map(|p| (p.name.as_str(), names.as_slice())),
        )?;
        slots.insert(field.clone(), Slot::Text(text));
    }
    projected
        .map(|(_, fields)| fields)
        .ok_or_else(|| "列を指定するメソッドがありません".to_string())
}

fn reduce_terminal<'a>(
    di: &'a ResolvedDi,
    builder: &'a ClassDecl,
    method: &'a MethodDecl,
    slots: &HashMap<String, Slot>,
    ident_field: &str,
    table_field: &str,
    ident_value: &str,
    projected: Option<Vec<StructField>>,
) -> Result<Option<ConstQueryPlan<'a>>, String> {
    let Some((Stmt::Return(expr), body)) = method.body.stmts.split_last() else {
        return Err(format!("{} は値を返してください", method.name));
    };
    let owner_field = slots
        .iter()
        .find(|(_, slot)| matches!(slot, Slot::Owner))
        .map(|(name, _)| name.as_str());
    let mut locals = HashMap::new();
    for stmt in body {
        let Stmt::Let {
            name,
            type_ann: None,
            init: Some(value),
        } = stmt
        else {
            return Err(format!(
                "{} の SQL はコンパイル時に確定する必要があります",
                method.name
            ));
        };
        let text = fold_text(
            value,
            slots,
            &locals,
            ident_field,
            table_field,
            ident_value,
            None,
        )?;
        locals.insert(name.clone(), text);
    }
    if let Expr::MethodCall {
        receiver,
        method: called,
        args,
        type_args,
        ..
    } = expr
    {
        if this_field(receiver) == owner_field && owner_field.is_some() && type_args.len() == 1 {
            return decode_projection(
                di,
                builder,
                method,
                type_args,
                std::slice::from_ref(expr),
                slots,
                &locals,
                ident_field,
                table_field,
                ident_value,
                projected,
                owner_field,
                true,
            );
        }
        if called == "decode"
            && matches!(receiver.as_ref(), Expr::Variable { name, .. } if name == "Json")
        {
            return decode_projection(
                di,
                builder,
                method,
                type_args,
                args,
                slots,
                &locals,
                ident_field,
                table_field,
                ident_value,
                projected,
                owner_field,
                false,
            );
        }
        if let Some(owner) = owner_field {
            if this_field(receiver).is_some_and(|field| field != owner) {
                return Err(format!(
                    "{}() は this.{owner} に SQL の実行を委譲してください",
                    method.name
                ));
            }
        }
    }
    let sql = fold_text(
        expr,
        slots,
        &locals,
        ident_field,
        table_field,
        ident_value,
        None,
    )?;
    Ok(Some(ConstQueryPlan {
        returns_text: true,
        sql,
        row_struct: String::new(),
        fields: Vec::new(),
        call_receiver: None,
        call_method: "",
        direct: false,
        owner_type: String::new(),
    }))
}

fn decode_projection<'a>(
    di: &'a ResolvedDi,
    builder: &'a ClassDecl,
    method: &'a MethodDecl,
    type_args: &[String],
    args: &'a [Expr],
    slots: &HashMap<String, Slot>,
    locals: &HashMap<String, String>,
    ident_field: &str,
    table_field: &str,
    ident_value: &str,
    projected: Option<Vec<StructField>>,
    owner_field: Option<&str>,
    direct: bool,
) -> Result<Option<ConstQueryPlan<'a>>, String> {
    let element = type_args
        .first()
        .and_then(|ty| {
            if direct {
                Some(ty.clone())
            } else {
                json_list_element(ty)
            }
        })
        .ok_or("Json.decode で投影行を返してください")?;
    if !builder.type_params.iter().any(|p| p == &element) {
        return Err("投影行には object の型パラメータを指定してください".into());
    }
    let [
        Expr::MethodCall {
            receiver,
            method: called,
            args: call_args,
            type_args,
            ..
        },
    ] = args
    else {
        return Err(format!(
            "{}() は this.{} に SQL の実行を委譲してください",
            method.name,
            owner_field.unwrap_or("owner")
        ));
    };
    let owner = owner_field.ok_or("クエリの接続所有者がありません")?;
    if this_field(receiver) != Some(owner) || (!direct && !type_args.is_empty()) {
        return Err(format!(
            "{}() は this.{owner} に SQL の実行を委譲してください",
            method.name
        ));
    }
    let owner_ty = private_field_type(builder, owner).ok_or("クエリの接続所有者がありません")?;
    let owner_class = di
        .classes
        .get(owner_ty)
        .ok_or_else(|| format!("クラスが見つかりません: {owner_ty}"))?;
    let callee = owner_class
        .methods
        .iter()
        .find(|m| m.name == *called)
        .ok_or_else(|| format!("{owner_ty}.{called} がありません"))?;
    if direct
        && (callee.type_params.len() != 1
            || callee
                .return_type_name
                .as_deref()
                .and_then(json_list_element)
                .as_ref()
                != callee.type_params.first())
    {
        return Err(format!("{called}<T> は List<T> を返してください"));
    }
    let [param] = callee.params.as_slice() else {
        return Err(format!(
            "{called} は string を受け取り投影行を返してください"
        ));
    };
    if param.type_name != "string" {
        return Err(format!(
            "{called} は string を受け取り投影行を返してください"
        ));
    }
    let [sql_expr] = call_args.as_slice() else {
        return Err(format!("{called} には SQL 文字列を 1 個渡してください"));
    };
    let sql = fold_text(
        sql_expr,
        slots,
        locals,
        ident_field,
        table_field,
        ident_value,
        None,
    )?;
    let fields = projected.ok_or("列を 1 個以上指定してください")?;
    Ok(Some(ConstQueryPlan {
        returns_text: false,
        sql,
        row_struct: anonymous_struct_name(&fields),
        fields,
        call_receiver: Some(receiver),
        direct,
        owner_type: owner_ty.into(),
        call_method: called,
    }))
}

fn fold_text(
    expr: &Expr,
    slots: &HashMap<String, Slot>,
    locals: &HashMap<String, String>,
    ident_field: &str,
    table_field: &str,
    ident_value: &str,
    columns: Option<(&str, &[String])>,
) -> Result<String, String> {
    match expr {
        Expr::String(text) => Ok(text.clone()),
        Expr::Variable { name, .. } => locals
            .get(name)
            .cloned()
            .ok_or_else(|| format!("未知の変数: {name}")),
        Expr::Field { object, field }
            if field == ident_field && this_field(object) == Some(table_field) =>
        {
            Ok(ident_value.to_string())
        }
        Expr::Field { object, field } if matches!(object.as_ref(), Expr::This) => {
            match slots.get(field) {
                Some(Slot::Text(text)) => Ok(text.clone()),
                _ => Err(format!("未初期化または未知のフィールド: {field}")),
            }
        }
        Expr::Binary { op, left, right } if op == "+" => Ok(format!(
            "{}{}",
            fold_text(
                left,
                slots,
                locals,
                ident_field,
                table_field,
                ident_value,
                columns
            )?,
            fold_text(
                right,
                slots,
                locals,
                ident_field,
                table_field,
                ident_value,
                columns
            )?
        )),
        Expr::MethodCall {
            receiver,
            method,
            args,
            type_args,
            ..
        } if method == "replaceAll" && type_args.is_empty() => {
            let [Expr::String(from), Expr::String(to)] = args.as_slice() else {
                return Err("replaceAll には文字列定数が必要です".into());
            };
            Ok(fold_text(
                receiver,
                slots,
                locals,
                ident_field,
                table_field,
                ident_value,
                columns,
            )?
            .replace(from, to))
        }
        Expr::MethodCall {
            receiver,
            method,
            args,
            type_args,
            ..
        } if method == "join" && type_args.is_empty() => {
            let Expr::Variable { name, .. } = receiver.as_ref() else {
                return Err("コンパイル時に文字列を確定できません".into());
            };
            let Some((param, names)) = columns else {
                return Err("コンパイル時に文字列を確定できません".into());
            };
            if name != param {
                return Err("コンパイル時に文字列を確定できません".into());
            }
            let [Expr::String(sep)] = args.as_slice() else {
                return Err("join の区切りは文字列定数です".into());
            };
            Ok(names.join(sep))
        }
        _ => Err("コンパイル時に文字列を確定できません".into()),
    }
}

fn this_field(expr: &Expr) -> Option<&str> {
    match expr {
        Expr::Field { object, field } if matches!(object.as_ref(), Expr::This) => Some(field),
        _ => None,
    }
}

fn peel(expr: &Expr) -> (Vec<Step<'_>>, &Expr) {
    let mut steps = Vec::new();
    let mut cur = expr;
    while let Expr::MethodCall {
        receiver,
        method,
        args,
        type_args,
        ..
    } = cur
    {
        steps.push(Step {
            method,
            args,
            type_args,
        });
        cur = receiver;
    }
    steps.reverse();
    (steps, cur)
}
