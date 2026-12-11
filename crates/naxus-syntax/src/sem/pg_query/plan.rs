//! codegen 用: `from.select.many` を SQL + 行 struct に畳む。

use crate::ast::Expr;
use crate::sem::pg_catalog::TableCatalogEntry;
use crate::sem::pg_query::column_list::{build_select_sql, parse_projection_args};
use crate::sem::pg_query::projection::projection_struct_name;

#[derive(Debug, Clone)]
pub struct PgManyPlan {
    pub sql: String,
    pub row_struct: String,
    pub columns: Vec<String>,
}

pub fn plan_pg_many_call(
    catalog: &[TableCatalogEntry],
    many_receiver: &Expr,
    many_args: &[Expr],
) -> Result<Option<PgManyPlan>, String> {
    if !many_args.is_empty() {
        return Ok(None);
    }
    let Expr::MethodCall {
        receiver: select_recv,
        method: select_method,
        args: select_args,
        ..
    } = many_receiver
    else {
        return Ok(None);
    };
    if select_method != "select" || select_args.is_empty() {
        return Ok(None);
    }
    let Expr::MethodCall {
        receiver: from_recv,
        method: from_method,
        args: from_args,
        ..
    } = select_recv.as_ref()
    else {
        return Ok(None);
    };
    if from_method != "from" || from_args.len() != 1 {
        return Ok(None);
    }
    if !matches_pg_receiver(from_recv) {
        return Ok(None);
    }
    let sql_table = table_from_from_arg(catalog, &from_args[0])
        .ok_or_else(|| "from の引数がテーブルハンドルではありません".to_string())?;
    let cols = parse_projection_args(catalog, select_args).map_err(|d| d.message)?;
    let col_names: Vec<String> = cols.iter().map(|c| c.column.clone()).collect();
    let entry = catalog
        .iter()
        .find(|e| e.sql_table == sql_table)
        .ok_or_else(|| format!("catalog にテーブル `{sql_table}` がありません"))?;
    let row_struct = if col_names.len() == entry.columns.len()
        && col_names
            .iter()
            .all(|c| entry.columns.iter().any(|col| col.name == *c))
    {
        entry.row_struct_name.clone()
    } else {
        projection_struct_name(&entry.row_struct_name, &col_names)
    };
    let sql = build_select_sql(&sql_table, &col_names);
    Ok(Some(PgManyPlan {
        sql,
        row_struct,
        columns: col_names,
    }))
}

fn matches_pg_receiver(expr: &Expr) -> bool {
    match expr {
        Expr::Field { object, field } => matches!(object.as_ref(), Expr::This) && field == "pg",
        Expr::Variable { name, .. } => name == "pg",
        _ => false,
    }
}

fn table_from_from_arg(catalog: &[TableCatalogEntry], expr: &Expr) -> Option<String> {
    let Expr::Variable { name, .. } = expr else {
        return None;
    };
    catalog
        .iter()
        .find(|e| e.handle_ident == *name)
        .map(|e| e.sql_table.clone())
}