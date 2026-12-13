//! ジェネリック宣言と具体化したモジュール定数に基づくクエリの畳み込み。

mod column_list;
mod plan;
mod query;
mod template;

pub use plan::{PgManyPlan, plan_pg_many_call};
pub use query::try_infer_pg_many_return;
pub use template::{Template, check_template, is_compile_time_pg_chain_method, is_query_template};
