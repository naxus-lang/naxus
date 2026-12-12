//! codegen 用: `from.select.many` を SQL + 行 struct に畳む。

use crate::ast::{ClassDecl, Expr};
use crate::di::ResolvedDi;
use crate::sem::pg_query::column_list::parse_projection_args;
use crate::sem::pg_query::projection::projection_struct_name;

#[derive(Debug, Clone)]
pub struct PgManyPlan<'a> {
    pub receiver: &'a Expr,
    pub owner: &'a str,
    pub handle_field: &'a str,
    pub row_base: &'a str,
    pub sql: String,
    pub row_struct: String,
    pub columns: Vec<String>,
}

pub fn plan_pg_many_call<'a>(
    di: &'a ResolvedDi,
    caller: Option<&ClassDecl>,
    call: &'a Expr,
) -> Result<Option<PgManyPlan<'a>>, String> {
    let catalog = &di.decorator_artifacts.table_catalog;
    let Expr::MethodCall {
        receiver: many_receiver,
        method,
        args,
        type_args,
        ..
    } = call
    else {
        return Ok(None);
    };
    if !args.is_empty() || !type_args.is_empty() || di.query_templates.is_empty() {
        return Ok(None);
    }
    let Expr::MethodCall {
        receiver: select_recv,
        method: select_method,
        args: select_args,
        type_args: select_types,
        ..
    } = many_receiver.as_ref()
    else {
        return Ok(None);
    };
    if select_args.is_empty() || !select_types.is_empty() {
        return Ok(None);
    }
    let Expr::MethodCall {
        receiver: from_recv,
        method: from_method,
        args: from_args,
        type_args: from_types,
        ..
    } = select_recv.as_ref()
    else {
        return Ok(None);
    };
    let Expr::Field { object, field } = from_recv.as_ref() else {
        return Ok(None);
    };
    if !matches!(**object, Expr::This) || !from_types.is_empty() {
        return Ok(None);
    }
    let Some(template) = di.query_templates.iter().find(|t| {
        t.terminal == *method
            && t.projection == *select_method
            && t.factory == *from_method
            && caller.is_none_or(|c| {
                c.ctor_params
                    .iter()
                    .any(|p| p.name == *field && p.type_name == t.owner)
            })
    }) else {
        return Ok(None);
    };
    let [Expr::Variable { name, .. }] = from_args.as_slice() else {
        return Err("from の引数がテーブルハンドルではありません".into());
    };
    let entry = catalog
        .iter()
        .find(|e| e.handle_ident == *name)
        .ok_or_else(|| format!("未知のテーブルハンドルです: {name}"))?;
    let sql_table = &entry.sql_table;
    let cols = parse_projection_args(catalog, select_args).map_err(|d| d.message)?;
    if cols.iter().any(|c| c.sql_table != *sql_table) {
        return Err(format!(
            "select の列は from({sql_table}) のテーブルに属している必要があります"
        ));
    }
    let col_names: Vec<_> = cols.into_iter().map(|c| c.column).collect();
    let mut seen = std::collections::HashSet::new();
    if col_names.iter().any(|c| !seen.insert(c)) {
        return Err("select の列が重複しています".into());
    }
    let row_struct = if col_names.len() == entry.columns.len() {
        entry.row_struct_name.clone()
    } else {
        projection_struct_name(&entry.row_struct_name, &col_names)
    };
    let sql = template.render(sql_table, &col_names);
    Ok(Some(PgManyPlan {
        receiver: from_recv,
        owner: &template.owner,
        handle_field: &template.handle_field,
        row_base: &entry.row_struct_name,
        sql,
        row_struct,
        columns: col_names,
    }))
}
