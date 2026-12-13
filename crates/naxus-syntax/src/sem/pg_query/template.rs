//! Fold the .nx builder before codegen. Only the connection is a runtime value.
//! The query text is an ordinary constant string: literals, concatenation,
//! the expanded identifier, and a join of the selected names.
//! Unsupported statements must fail here, never disappear during folding.

use std::collections::HashMap;

use crate::ast::{ClassDecl, DeclKind, Expr, MethodDecl, Stmt, StructDecl};
use crate::di::ResolvedDi;
use crate::diagnostic::Diagnostic;
use crate::sem::types::{primitive_name_to_val, private_field_type};

pub fn is_query_template(di: &ResolvedDi, class: &str) -> bool {
    di.query_templates.iter().any(|t| t.builder == class)
}

pub fn is_compile_time_pg_chain_method(di: &ResolvedDi, class: &str, method: &str) -> bool {
    di.query_templates.iter().any(|t| {
        (class == t.owner && (method == t.factory || method == t.executor))
            || (class == t.builder && (method == t.projection || method == t.terminal))
    })
}

/// Discover the builder through its table parameter and return type. Names alone
/// must never exempt a method from ordinary type checking or IR generation.
pub fn check_template(di: &mut ResolvedDi) -> Result<(), Diagnostic> {
    let mut templates = Vec::new();
    for owner in di.classes.values() {
        for factory in &owner.methods {
            let Some(result) = factory.return_type_name.as_deref() else {
                continue;
            };
            let base = result
                .split_once('<')
                .map_or(result, |(base, _)| base.trim());
            let Some(query) = di.classes.get(base) else {
                continue;
            };
            // A fluent method returns its own object; it is not a factory.
            // Only generic objects can be templates: runtime objects are not generic.
            if owner.name == query.name
                || (factory.type_params.is_empty() && query.kind != DeclKind::Object)
                || (query.kind == DeclKind::Object && query.type_params.is_empty())
            {
                continue;
            }
            let template = compile(di, owner, factory, query)
                .map_err(|e| Diagnostic::new(format!("{}.{}: {e}", owner.name, factory.name)))?;
            if let Some(template) = template {
                templates.push(template);
            }
        }
    }
    di.query_templates = templates;
    Ok(())
}

/// A compile-time string. `Ident` and `Join` are filled with plain text at the call.
#[derive(Clone, Debug)]
enum Const {
    Text(String),
    /// The table handle's expanded identifier.
    Ident,
    /// Selected names concatenated with this separator.
    Join(String),
}

#[derive(Clone, Debug)]
pub struct Template {
    pub owner: String,
    pub factory: String,
    pub builder: String,
    pub projection: String,
    pub terminal: String,
    pub(crate) executor: String,
    pub handle_field: String,
    pub(super) table_type: String,
    pub(super) column_type: String,
    sql: Vec<Const>,
}

impl Template {
    /// Substitute the identifier and the joined names, then concatenate.
    /// Quoting stays in the surrounding text.
    pub fn eval(&self, ident: &str, names: &[String]) -> String {
        let mut sql = String::new();
        for piece in &self.sql {
            match piece {
                Const::Text(s) => sql.push_str(s),
                Const::Ident => sql.push_str(ident),
                Const::Join(sep) => sql.push_str(&names.join(sep)),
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

// Type references in signatures are strings. Match the entire application,
// including the two arguments, in the declaration's own type parameter scope.
fn applied_base<'a>(ty: &'a str, first: &str, second: &str) -> Option<&'a str> {
    let (base, args) = ty.split_once('<')?;
    let (a, b) = args.strip_suffix('>')?.split_once(',')?;
    (a.trim() == first && b.trim() == second).then_some(base.trim())
}

fn type_pair<'a>(decl: &str, params: &'a [String]) -> Result<(&'a str, &'a str), String> {
    if let [a, b] = params {
        if a != b
            && params.iter().all(|p| {
                !matches!(p.as_str(), "" | "?" | "_") && primitive_name_to_val(p).is_none()
            })
        {
            return Ok((a, b));
        }
    }
    Err(format!("{decl} には異なる型パラメータが 2 個必要です"))
}

fn lookup_struct<'a>(di: &'a ResolvedDi, name: &str) -> Result<&'a StructDecl, String> {
    di.structs
        .get(name)
        .filter(|_| !di.classes.contains_key(name))
        .ok_or_else(|| format!("ジェネリック struct `{name}` が必要です"))
}

// Resolve both the identifier field and the projected column declaration
// from the descriptor itself, even when no schema has been imported yet.
fn descriptor<'a>(di: &'a ResolvedDi, name: &str) -> Result<(&'a str, &'a str), String> {
    let decl = lookup_struct(di, name)?;
    let (owner, row) = type_pair(name, &decl.type_params)?;
    let [id, columns] = decl.fields.as_slice() else {
        return Err(format!("{name} には識別子と列の展開が必要です"));
    };
    if id.spread_source().is_some()
        || id.nullable
        || id.type_name != owner
        || !id.type_args.is_empty()
        || columns.spread_source() != Some(row)
        || columns.nullable
        || columns.type_args != [owner, "_"]
        || columns.type_name == name
        || decl.type_params.contains(&columns.type_name)
    {
        return Err(format!("{name} のテーブル識別子または列の展開型が不正です"));
    }
    let column = lookup_struct(di, &columns.type_name)?;
    type_pair(&column.name, &column.type_params)?;
    Ok((&id.name, &column.name))
}

// A symbolic query borrows its owner, never the owner's native handle.
// Each invocation starts with fresh bindings; nothing is put in the DI arena.
fn compile(
    di: &ResolvedDi,
    pg: &ClassDecl,
    from: &MethodDecl,
    query: &ClassDecl,
) -> Result<Option<Template>, String> {
    // Any other generic object is an ordinary factory, not a query.
    if pg.kind != DeclKind::Class
        || !pg.type_params.is_empty()
        || query.kind != DeclKind::Object
        || !query.decorators.is_empty()
        || !query.ctor_params.is_empty()
        || di.structs.contains_key(&query.name)
        || query.methods.len() != 2
    {
        return Ok(None);
    }
    let source = factory_bindings(di, pg, from, query)?;
    let (select, fields) = projection(query, &source)?;
    let (many, executor, sql) = terminal(query, &source, &fields)?;
    let handle = executor_handle(di, pg, executor)?;
    Ok(Some(Template {
        owner: pg.name.clone(),
        factory: from.name.clone(),
        builder: query.name.clone(),
        projection: select.name.clone(),
        terminal: many.into(),
        executor: executor.into(),
        handle_field: handle.into(),
        table_type: source.table_type.into(),
        column_type: source.column_type.into(),
        sql,
    }))
}

struct Bindings<'a> {
    owner: &'a str,
    table: &'a str,
    columns: &'a str,
    identifier: &'a str,
    table_type: &'a str,
    column_type: &'a str,
}

fn factory_bindings<'a>(
    di: &'a ResolvedDi,
    pg: &ClassDecl,
    from: &'a MethodDecl,
    query: &ClassDecl,
) -> Result<Bindings<'a>, String> {
    check_method(pg, from)?;
    let [param] = from.params.as_slice() else {
        return Err(format!("{} はテーブル 1 引数です", from.name));
    };
    let (name, row) = type_pair(&from.name, &from.type_params)?;
    let (q_name, q_row) = type_pair(&query.name, &query.type_params)?;
    let table_type = applied_base(&param.type_name, name, row)
        .ok_or_else(|| format!("{} のテーブルの型引数が不正です", from.name))?;
    let (identifier, column_type) = descriptor(di, table_type)?;
    let result = from
        .return_type_name
        .as_deref()
        .and_then(|ty| applied_base(ty, name, row));
    if param.is_variadic
        || result != Some(&query.name)
        || from
            .type_params
            .iter()
            .any(|p| p == table_type || p == &query.name)
        || query
            .type_params
            .iter()
            .any(|p| p == table_type || p == column_type || p == &query.name || p == &pg.name)
    {
        return Err(format!(
            "{} の型パラメータと戻り型が一致しません",
            from.name
        ));
    }
    let [
        Stmt::Return(Expr::New {
            type_name,
            struct_fields,
            type_args,
            entries,
            field_map: None,
            ..
        }),
    ] = from.body.stmts.as_slice()
    else {
        return Err(format!(
            "new {} の値を返してください（native はクラスではありません）",
            query.name
        ));
    };
    if type_name != &query.name
        || type_args != &from.type_params
        || !entries.is_empty()
        || query.instance_fields.len() != 3
        || struct_fields.len() != 3
    {
        return Err(format!("{} の初期化が不正です", query.name));
    }
    let mut owner = None;
    let mut table = None;
    let mut columns = None;
    for (name, value) in struct_fields {
        match private_field_type(query, name) {
            Some("native") => return Err(format!("{} は native を保持できません", query.name)),
            Some(ty) if ty == pg.name => {
                if !matches!(value, Expr::This) {
                    return Err(format!("{}.{name} には this を渡してください", query.name));
                }
                owner = Some(name.as_str());
            }
            Some("string") if matches!(value, Expr::String(s) if s.is_empty()) => {
                columns = Some(name);
            }
            Some(ty)
                if applied_base(ty, q_name, q_row) == Some(table_type)
                    && matches!(value, Expr::Variable { name, .. } if name == &param.name) =>
            {
                table = Some(name);
            }
            _ => return Err(format!("{}.{name} の初期値が不正です", query.name)),
        }
    }
    Ok(Bindings {
        owner: owner.ok_or("クエリの接続所有者がありません")?,
        table: table.ok_or("クエリのテーブルがありません")?,
        columns: columns.ok_or("クエリの列文字列がありません")?,
        table_type,
        column_type,
        identifier,
    })
}

type Strings = HashMap<String, Vec<Const>>;

fn projection<'a>(
    query: &'a ClassDecl,
    source: &Bindings<'_>,
) -> Result<(&'a MethodDecl, Strings), String> {
    let select = query
        .methods
        .iter()
        .find(|m| matches!(m.params.as_slice(), [p] if p.is_variadic))
        .ok_or("列を指定するメソッドがありません")?;
    check_method(query, select)?;
    let [cols] = select.params.as_slice() else {
        return Err(format!("{} には列が必要です", select.name));
    };
    let (name, row) = type_pair(&query.name, &query.type_params)?;
    let result = select
        .return_type_name
        .as_deref()
        .and_then(|ty| applied_base(ty, name, row));
    if !select.type_params.is_empty()
        || applied_base(&cols.type_name, name, "?") != Some(source.column_type)
        || result != Some(&query.name)
    {
        return Err(format!(
            "{} は列 {}<{name}, ?> を受け取り {}<{name}, {row}> を返してください",
            select.name, source.column_type, query.name
        ));
    }
    let mut fields = HashMap::from([(source.columns.to_owned(), Vec::new())]);
    let Some((Stmt::Return(Expr::This), assignments)) = select.body.stmts.split_last() else {
        return Err(format!("{} は this を返してください", select.name));
    };
    for stmt in assignments {
        let Stmt::SetField { field, value } = stmt else {
            return Err(format!(
                "{} はコンパイル時のフィールド代入のみ対応しています",
                select.name
            ));
        };
        if field != source.columns {
            return Err(format!(
                "{}.{field} は string フィールドではありません",
                query.name
            ));
        }
        let parts = fold(value, source, &fields, &HashMap::new(), Some(&cols.name))?;
        fields.insert(field.clone(), parts);
    }

    Ok((select, fields))
}

fn terminal<'a>(
    query: &'a ClassDecl,
    source: &Bindings<'_>,
    fields: &Strings,
) -> Result<(&'a str, &'a str, Vec<Const>), String> {
    let many = query
        .methods
        .iter()
        .find(|m| m.params.is_empty())
        .ok_or("クエリを実行するメソッドがありません")?;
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
        return Err(format!(
            "{} は接続所有者のメソッドを返してください",
            many.name
        ));
    };
    if !many.type_params.is_empty()
        || many.return_type_name.is_some()
        || !type_args.is_empty()
        || this_field(receiver) != Some(source.owner)
    {
        return Err(format!(
            "{}() は this.{} に SQL の実行を委譲してください",
            many.name, source.owner
        ));
    }
    let [sql] = args.as_slice() else {
        return Err(format!("{method} には SQL 文字列を 1 個渡してください"));
    };
    let mut locals = HashMap::new();
    for stmt in body {
        let Stmt::Let {
            name,
            type_ann: None,
            init: Some(expr),
        } = stmt
        else {
            return Err(format!(
                "{} の SQL はコンパイル時に確定する必要があります",
                many.name
            ));
        };
        let value = fold(expr, source, fields, &locals, None)?;
        if locals.insert(name.clone(), value).is_some() {
            return Err(format!("{}: {name} が重複しています", many.name));
        }
    }
    let sql = fold(sql, source, fields, &locals, None)?;
    if !sql.iter().any(|p| matches!(p, Const::Ident))
        || !sql.iter().any(|p| matches!(p, Const::Join(_)))
    {
        return Err(format!(
            "{} の SQL には対象テーブルと選択列が必要です",
            many.name
        ));
    }
    Ok((&many.name, method, sql))
}

// The helper is folded too. Only accept the exact operation emitted by codegen:
// read the owner's current handle, pass the SQL unchanged, decode the projection.
fn executor_handle<'a>(di: &ResolvedDi, pg: &'a ClassDecl, name: &str) -> Result<&'a str, String> {
    let executor = pg
        .methods
        .iter()
        .find(|m| m.name == name)
        .ok_or_else(|| format!("{}.{} がありません", pg.name, name))?;
    check_method(pg, executor)?;
    let [param] = executor.params.as_slice() else {
        return Err(format!("{name} は SQL 文字列 1 引数です"));
    };
    if !executor.type_params.is_empty()
        || executor.return_type_name.is_some()
        || param.is_variadic
        || param.type_name != "string"
        || param.name == "Json"
    {
        return Err(format!("{name} は string を受け取り投影行を返してください"));
    }
    let [
        Stmt::Return(Expr::MethodCall {
            receiver,
            method,
            args,
            type_args,
            ..
        }),
    ] = executor.body.stmts.as_slice()
    else {
        return Err(format!(
            "{name} は Json.decode の return のみ対応しています"
        ));
    };
    if !type_args.is_empty()
        || !matches!(receiver.as_ref(), Expr::Variable { name, .. } if name == "Json")
        || method != "decode"
    {
        return Err(format!("{name} は Json.decode で投影行を返してください"));
    }
    let [Expr::Call { callee, args }] = args.as_slice() else {
        return Err("JSON 取得式が不正です".into());
    };
    let [conn, sql] = args.as_slice() else {
        return Err("SQL 実行には接続と SQL が必要です".into());
    };
    let handle = this_field(conn)
        .filter(|field| private_field_type(pg, field) == Some("native"))
        .ok_or("接続には所有者の一意な native フィールドが必要です")?;
    let ffi = di
        .extern_fns
        .get(callee)
        .ok_or_else(|| format!("未定義の関数です: {callee}"))?;
    if callee != "naxus_pg_ds_query_json"
        || !matches!(sql, Expr::Variable { name, .. } if name == &param.name)
        || !ffi.is_extern
        || ffi.return_type_name != "native"
        || !matches!(ffi.params.as_slice(), [a, b] if !a.is_variadic && !b.is_variadic
            && a.type_name == "native" && b.type_name == "string")
    {
        return Err("JSON 取得には接続ハンドルと SQL 引数をそのまま渡してください".into());
    }
    Ok(handle)
}

fn fold(
    expr: &Expr,
    source: &Bindings<'_>,
    fields: &Strings,
    locals: &Strings,
    columns: Option<&str>,
) -> Result<Vec<Const>, String> {
    match expr {
        Expr::String(s) => Ok(vec![Const::Text(s.clone())]),
        Expr::Variable { name, .. } => locals
            .get(name)
            .cloned()
            .ok_or_else(|| format!("未知の変数: {name}")),
        Expr::Field { object, field }
            if field == source.identifier && this_field(object) == Some(source.table) =>
        {
            Ok(vec![Const::Ident])
        }
        Expr::Field { object, field } if matches!(**object, Expr::This) => fields
            .get(field)
            .cloned()
            .ok_or_else(|| format!("未初期化または未知のフィールド: {field}")),
        Expr::Binary { op, left, right } if op == "+" => {
            let mut parts = fold(left, source, fields, locals, columns)?;
            parts.extend(fold(right, source, fields, locals, columns)?);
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
            Ok(vec![Const::Join(sep.clone())])
        }
        _ => Err("コンパイル時に文字列を確定できません".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::{Const, Template};

    #[test]
    fn eval_concatenates_the_identifier_and_joined_names() {
        let template = Template {
            owner: String::new(),
            factory: String::new(),
            builder: String::new(),
            projection: String::new(),
            terminal: String::new(),
            executor: String::new(),
            handle_field: String::new(),
            table_type: String::new(),
            column_type: String::new(),
            sql: vec![
                Const::Text("SELECT \"".into()),
                Const::Join("\", \"".into()),
                Const::Text("\" FROM \"".into()),
                Const::Ident,
                Const::Text("\"".into()),
            ],
        };
        assert_eq!(
            template.eval("users", &["id".into(), "name".into()]),
            "SELECT \"id\", \"name\" FROM \"users\""
        );
    }
}
