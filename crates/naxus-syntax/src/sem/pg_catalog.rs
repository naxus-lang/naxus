//! `pgTable(...)` が埋めるテーブル catalog と列ブランド。

#[derive(Debug, Clone)]
pub struct TableColumn {
    pub name: String,
    pub type_name: String,
    pub nullable: bool,
}

#[derive(Debug, Clone)]
pub struct TableCatalogEntry {
    pub sql_table: String,
    pub handle_ident: String,
    pub row_struct_name: String,
    pub columns: Vec<TableColumn>,
}

#[derive(Debug, Clone)]
pub struct ColumnBrandMeta {
    pub sql_table: String,
    pub column: String,
    pub value_type_name: String,
    pub nullable: bool,
}

/// SQL テーブル名と列名からブランド型名（例: `Col_users_id`）。
pub fn column_brand_type_name(sql_table: &str, column: &str) -> String {
    format!("Col_{sql_table}_{column}")
}

pub fn table_entry_by_handle<'a>(
    catalog: &'a [TableCatalogEntry],
    handle: &str,
) -> Option<&'a TableCatalogEntry> {
    catalog.iter().find(|e| e.handle_ident == handle)
}