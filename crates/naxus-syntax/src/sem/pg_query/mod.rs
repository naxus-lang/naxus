//! `pgTable` catalog に基づく `from` / `select` / `many` のコンパイル時計画。

mod column_list;
mod plan;
mod projection;
mod query;

pub use column_list::build_select_sql;
pub use plan::{plan_pg_many_call, PgManyPlan};
pub use projection::projection_struct_name;
pub use query::{
    resolve_column_ref_on_table, resolve_table_handle_type, try_infer_pg_many_return,
    PG_QUERY_CLASS,
};