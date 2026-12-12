//! `pgTable` catalog に基づく `from` / `select` / `many` のコンパイル時計画。

mod column_list;
mod plan;
mod projection;
mod query;
mod template;

pub use plan::{plan_pg_many_call, PgManyPlan};
pub use projection::projection_struct_name;
pub use query::{resolve_column_ref_on_table, resolve_table_handle_type, try_infer_pg_many_return};
pub use template::{check_template, is_compile_time_pg_chain_method, is_query_template, Template};
