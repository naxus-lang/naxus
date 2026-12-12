//! ORM: `pg.nx` の `PgQuery` + `.many()` のコンパイル時 `List` 推論。

use crate::ast::Expr;
use crate::diagnostic::Diagnostic;
use crate::sem::pg_catalog::{column_brand_type_name, table_entry_by_handle, TableCatalogEntry};
use crate::sem::pg_query::plan::plan_pg_many_call;
use crate::sem::pg_query::projection::{anon_row_type_from_struct_name, ensure_projection_struct};
use crate::sem::types::{MethodTypes, ValType};

fn err(where_at: &str, msg: impl Into<String>) -> Diagnostic {
    Diagnostic::new(format!("{}: {}", where_at, msg.into()))
}

pub fn try_infer_pg_many_return(
    ctx: &mut MethodTypes<'_>,
    call: &Expr,
    where_at: &str,
) -> Result<Option<ValType>, Diagnostic> {
    let catalog = &ctx.di.decorator_artifacts.table_catalog;
    if catalog.is_empty() {
        return Ok(None);
    }
    let plan = plan_pg_many_call(ctx.di, Some(ctx.class), call).map_err(|e| err(where_at, e))?;
    let Some(plan) = plan else {
        return Ok(None);
    };
    let proj = if plan.row_struct == plan.row_base {
        plan.row_struct
    } else {
        ensure_projection_struct(
            ctx.extra_structs,
            &ctx.di.structs,
            catalog,
            plan.row_base,
            &plan.columns,
        )
        .map_err(|m| err(where_at, m))?
    };
    let anon = anon_row_type_from_struct_name(ctx.extra_structs, &ctx.di.structs, &proj)
        .map_err(|m| err(where_at, m))?;
    Ok(Some(ValType::ListInstance {
        element_type: proj,
        anon_element: Some(Box::new(anon)),
    }))
}

pub fn resolve_table_handle_type(catalog: &[TableCatalogEntry], name: &str) -> Option<ValType> {
    table_entry_by_handle(catalog, name).map(|e| ValType::TableHandle {
        sql_table: e.sql_table.clone(),
    })
}

pub fn resolve_column_ref_on_table(
    catalog: &[TableCatalogEntry],
    sql_table: &str,
    field: &str,
) -> Option<ValType> {
    let entry = catalog.iter().find(|e| e.sql_table == sql_table)?;
    if !entry.columns.iter().any(|c| c.name == field) {
        return None;
    }
    let col = entry.columns.iter().find(|c| c.name == field)?;
    Some(ValType::ColumnBrand {
        brand: column_brand_type_name(sql_table, field),
        sql_table: sql_table.to_string(),
        column: field.to_string(),
        value_type_name: col.type_name.clone(),
    })
}