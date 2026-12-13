//! ジェネリック宣言と具体化したモジュール定数に基づくクエリの畳み込み。

mod column_list;
mod plan;
mod query;
mod template;

pub use plan::{ConstQueryPlan, plan_const_query};
pub use query::try_infer_const_query_return;
