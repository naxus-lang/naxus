//! Fold the .nx builder before codegen. Only the connection is a runtime value.
//! Unsupported statements must fail here, never disappear during folding.

use std::collections::HashMap;

use crate::ast::{ClassDecl, Expr, MethodDecl, Stmt};
use crate::di::ResolvedDi;
use crate::diagnostic::Diagnostic;
use crate::sem::types::{method_param_types, private_field_type, ValType};

pub fn is_query_template(di: &ResolvedDi, class: &str) -> bool {
    di.query_templates.iter().any(|t| t.builder == class)
}

pub fn is_compile_time_pg_chain_method(di: &ResolvedDi, class: &str, method: &str) -> bool {
    di.query_templates.iter().any(|t| {
        (class == t.owner && method == t.factory)
            || (class == t.builder && (method == t.projection || method == t.terminal))
    })
}

/// Discover the builder through its table parameter and return type. Names alone
/// must never exempt a method from ordinary type checking or IR generation.
pub fn check_template(di: &mut ResolvedDi) -> Result<(), Diagnostic> {
    let mut templates = Vec::new();
    for owner in di.classes.values() {
        for factory in &owner.methods {
            if !matches!(factory.params.as_slice(), [p] if p.type_name == "table") {
                continue;
            }
            let Some(query) = factory
                .return_type_name
                .as_ref()
                .and_then(|n| di.classes.get(n))
            else {
                continue;
            };
            if di
                .providers
                .iter()
                .chain(di.scope_providers.values().flatten())
                .any(|n| n == &query.name)
            {
                return Err(Diagnostic::new(format!(
                    "{} は DI で共有できません。{} で生成してください",
                    query.name, factory.name
                )));
            }
            let template = compile(di, owner, factory, query)
                .map_err(|e| Diagnostic::new(format!("{}.{}: {e}", owner.name, factory.name)))?;
            templates.push(template);
        }
    }
    di.query_templates = templates;
    Ok(())
}

#[derive(Clone, Debug)]
enum Part {
    Literal(String),
    Table,
    Columns(String),
}

#[derive(Clone, Debug)]
pub struct Template {
    pub owner: String,
    pub factory: String,
    pub builder: String,
    pub projection: String,
    pub terminal: String,
    pub handle_field: String,
    sql: Vec<Part>,
}

impl Template {
    pub fn render(&self, table: &str, columns: &[String]) -> String {
        let quote = |s: &str| format!("\"{}\"", s.replace('"', "\"\""));
        let mut sql = String::new();
        for part in &self.sql {
            match part {
                Part::Literal(s) => sql.push_str(s),
                Part::Table => sql.push_str(&quote(table)),
                Part::Columns(sep) => {
                    let names: Vec<_> = columns.iter().map(|s| quote(s)).collect();
                    sql.push_str(&names.join(sep));
                }
            }
        }
        sql
    }
}

fn check_method(class: &ClassDecl, method: &MethodDecl) -> Result<(), String> {
    if !method.decorators.is_empty()
        || class
            .methods
            .iter()
            .filter(|m| m.name == method.name)
            .count()
            != 1
    {
        return Err(format!(
            "{}.{} はデコレータなしで一度だけ定義してください",
            class.name, method.name
        ));
    }
    Ok(())
}

fn this_field(expr: &Expr) -> Option<&str> {
    match expr {
        Expr::Field { object, field } if matches!(**object, Expr::This) => Some(field),
        _ => None,
    }
}

// A symbolic query has one borrowed handle, a table and compile-time strings.
// Each invocation starts with fresh bindings; nothing is put in the DI arena.
fn compile(
    di: &ResolvedDi,
    pg: &ClassDecl,
    from: &MethodDecl,
    query: &ClassDecl,
) -> Result<Template, String> {
    let source = factory_bindings(pg, from, query)?;
    let (select, fields) = projection(di, query, source.table)?;
    let (many, sql) = terminal(di, query, &source, &fields)?;
    Ok(Template {
        owner: pg.name.clone(),
        factory: from.name.clone(),
        builder: query.name.clone(),
        projection: select.name.clone(),
        terminal: many.name.clone(),
        handle_field: source.owner_handle.into(),
        sql,
    })
}

struct Bindings<'a> {
    owner_handle: &'a str,
    query_handle: &'a str,
    table: &'a str,
}

fn factory_bindings<'a>(
    pg: &ClassDecl,
    from: &'a MethodDecl,
    query: &ClassDecl,
) -> Result<Bindings<'a>, String> {
    check_method(pg, from)?;
    let [param] = from.params.as_slice() else {
        return Err("from は table 1 引数です".into());
    };
    let [Stmt::Return(Expr::New {
        type_name,
        struct_fields,
        type_args,
        entries,
        ..
    })] = from.body.stmts.as_slice()
    else {
        return Err(format!(
            "new {} の値を返してください（native はクラスではありません）",
            query.name
        ));
    };
    if param.type_name != "table"
        || param.is_variadic
        || type_name != &query.name
        || !type_args.is_empty()
        || !entries.is_empty()
        || !query.ctor_params.is_empty()
        || struct_fields.len() != 2
    {
        return Err(format!("{} の初期化が不正です", query.name));
    }
    let mut handle = None;
    let mut table = None;
    for (name, value) in struct_fields {
        match private_field_type(query, name) {
            Some("native") => {
                let field = this_field(value)
                    .filter(|f| private_field_type(pg, f) == Some("native"))
                    .ok_or("接続には native フィールドが必要です")?;
                handle = Some((name, field));
            }
            Some("table") if matches!(value, Expr::Variable { name, .. } if name == &param.name) => {
                table = Some(name);
            }
            _ => return Err(format!("{}.{name} の初期値が不正です", query.name)),
        }
    }
    let (query_handle, owner_handle) = handle.ok_or("クエリの接続がありません")?;
    Ok(Bindings {
        owner_handle,
        query_handle,
        table: table.ok_or("クエリのテーブルがありません")?,
    })
}

type Strings = HashMap<String, Vec<Part>>;

fn projection<'a>(
    di: &ResolvedDi,
    query: &'a ClassDecl,
    table: &str,
) -> Result<(&'a MethodDecl, Strings), String> {
    let select = query
        .methods
        .iter()
        .find(|m| matches!(m.params.as_slice(), [p] if p.is_variadic))
        .ok_or("列を指定するメソッドがありません")?;
    check_method(query, select)?;
    let [cols] = select.params.as_slice() else {
        return Err("select には列が必要です".into());
    };
    let types = method_param_types(di, select).map_err(|e| e.to_string())?;
    if types[&cols.name] != ValType::SqlColumnParam
        || select.return_type_name.is_none()
        || crate::sem::types::method_return_type(di, &query.name, &select.name)
            .map_err(|e| e.to_string())?
            != ValType::ClassInstance(query.name.clone())
    {
        return Err(format!(
            "{} は列を受け取り {} を返してください",
            select.name, query.name
        ));
    }
    let mut fields = HashMap::new();
    let Some((Stmt::Return(Expr::This), assignments)) = select.body.stmts.split_last() else {
        return Err("select は this を返してください".into());
    };
    for stmt in assignments {
        let Stmt::SetField { field, value } = stmt else {
            return Err("select はコンパイル時のフィールド代入のみ対応しています".into());
        };
        if private_field_type(query, field) != Some("string") {
            return Err(format!(
                "{}.{field} は string フィールドではありません",
                query.name
            ));
        }
        let parts = fold(value, table, &fields, &HashMap::new(), Some(&cols.name))?;
        fields.insert(field.clone(), parts);
    }

    Ok((select, fields))
}

fn terminal<'a>(
    di: &ResolvedDi,
    query: &'a ClassDecl,
    source: &Bindings<'_>,
    fields: &Strings,
) -> Result<(&'a MethodDecl, Vec<Part>), String> {
    let many = query.methods.iter().find(|m| m.params.is_empty()
        && matches!(m.body.stmts.last(), Some(Stmt::Return(Expr::MethodCall { method, .. })) if method == "decode"))
        .ok_or("JSON デコードを行うメソッドがありません")?;
    check_method(query, many)?;
    let Some((
        Stmt::Return(Expr::MethodCall {
            receiver,
            method,
            args,
            type_args,
            ..
        }),
        body,
    )) = many.body.stmts.split_last()
    else {
        return Err("many に JSON デコードが必要です".into());
    };
    if many.return_type_name.is_some()
        || !type_args.is_empty()
        || !matches!(receiver.as_ref(), Expr::Variable { name, .. } if name == "Json")
        || method != "decode"
    {
        return Err("many() は Json.decode で投影行を返してください".into());
    }
    let [Expr::Call { callee, args }] = args.as_slice() else {
        return Err("JSON 取得式が不正です".into());
    };
    let [conn, sql] = args.as_slice() else {
        return Err("SQL 実行には接続と SQL が必要です".into());
    };
    let ffi = di
        .extern_fns
        .get(callee)
        .ok_or_else(|| format!("未定義の関数です: {callee}"))?;
    if callee != "naxus_pg_ds_query_json"
        || this_field(conn) != Some(source.query_handle)
        || ffi.return_type_name != "native"
        || !matches!(ffi.params.as_slice(), [a, b] if a.type_name == "native" && b.type_name == "string")
    {
        return Err("JSON 取得には接続ハンドルと SQL 文字列を渡してください".into());
    }
    let mut locals = HashMap::new();
    for stmt in body {
        let Stmt::Let {
            name,
            type_ann: None,
            init: Some(expr),
        } = stmt
        else {
            return Err("many の SQL はコンパイル時に確定する必要があります".into());
        };
        let value = fold(expr, source.table, fields, &locals, None)?;
        if locals.insert(name.clone(), value).is_some() {
            return Err(format!("many: {name} が重複しています"));
        }
    }
    let sql = fold(sql, source.table, fields, &locals, None)?;
    if !sql.iter().any(|p| matches!(p, Part::Table))
        || !sql.iter().any(|p| matches!(p, Part::Columns(_)))
    {
        return Err("many の SQL には from のテーブルと select の列が必要です".into());
    }
    Ok((many, sql))
}

fn fold(
    expr: &Expr,
    table: &str,
    fields: &Strings,
    locals: &Strings,
    columns: Option<&str>,
) -> Result<Vec<Part>, String> {
    match expr {
        Expr::String(s) => Ok(vec![Part::Literal(s.clone())]),
        Expr::Variable { name, .. } => locals
            .get(name)
            .cloned()
            .ok_or_else(|| format!("未知の変数: {name}")),
        Expr::Field { object, field }
            if field == "sqlIdentifier" && this_field(object) == Some(table) =>
        {
            Ok(vec![Part::Table])
        }
        Expr::Field { object, field } if matches!(**object, Expr::This) => fields
            .get(field)
            .cloned()
            .ok_or_else(|| format!("未初期化または未知のフィールド: {field}")),
        Expr::Binary { op, left, right } if op == "+" => {
            let mut parts = fold(left, table, fields, locals, columns)?;
            parts.extend(fold(right, table, fields, locals, columns)?);
            Ok(parts)
        }
        Expr::MethodCall {
            receiver,
            method,
            args,
            type_args,
            ..
        } if method == "join"
            && type_args.is_empty()
            && matches!(receiver.as_ref(), Expr::Variable { name, .. } if Some(name.as_str()) == columns) =>
        {
            let [Expr::String(sep)] = args.as_slice() else {
                return Err("join の区切りは文字列定数です".into());
            };
            Ok(vec![Part::Columns(sep.clone())])
        }
        _ => Err("コンパイル時に SQL 文字列を確定できません".into()),
    }
}
