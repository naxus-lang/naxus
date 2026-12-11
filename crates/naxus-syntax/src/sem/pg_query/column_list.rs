//! `select(users.id, …)` の列リスト。

use crate::ast::Expr;
use crate::diagnostic::Diagnostic;
use crate::sem::pg_catalog::TableCatalogEntry;

pub struct ParsedColumn {
    pub sql_table: String,
    pub column: String,
}

pub fn parse_projection_args(
    catalog: &[TableCatalogEntry],
    args: &[Expr],
) -> Result<Vec<ParsedColumn>, Diagnostic> {
    if args.is_empty() {
        return Err(Diagnostic::new(
            "select の列を 1 個以上指定してください（例: select(users.id, users.name)）".to_string(),
        ));
    }
    let mut out = Vec::new();
    let mut table: Option<String> = None;
    for elem in args {
        let col = column_ref_from_expr(catalog, elem)?;
        if let Some(ref t) = table {
            if *t != col.sql_table {
                return Err(Diagnostic::new(
                    "select の列は同じテーブルに属している必要があります".to_string(),
                ));
            }
        } else {
            table = Some(col.sql_table.clone());
        }
        out.push(col);
    }
    Ok(out)
}

fn column_ref_from_expr(
    catalog: &[TableCatalogEntry],
    expr: &Expr,
) -> Result<ParsedColumn, Diagnostic> {
    let Expr::Field { object, field } = expr else {
        return Err(Diagnostic::new(
            "select の引数は `users.列名` 形式の列参照です".to_string(),
        ));
    };
    let Expr::Variable { name: handle, .. } = object.as_ref() else {
        return Err(Diagnostic::new(
            "select の列参照は `テーブルハンドル.列` です".to_string(),
        ));
    };
    let Some(entry) = catalog.iter().find(|e| e.handle_ident == *handle) else {
        return Err(Diagnostic::new(format!(
            "未知のテーブルハンドル `{handle}`（`pgTable` の export を import しましたか？）"
        )));
    };
    if !entry.columns.iter().any(|c| c.name == *field) {
        return Err(Diagnostic::new(format!(
            "テーブル `{}` に列 `{field}` がありません",
            entry.sql_table
        )));
    }
    Ok(ParsedColumn {
        sql_table: entry.sql_table.clone(),
        column: field.clone(),
    })
}

pub fn build_select_sql(table: &str, columns: &[String]) -> String {
    let cols = columns.join(", ");
    format!("SELECT {cols} FROM {table}")
}