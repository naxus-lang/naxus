//! 字句・構文・AST（LLVM 非依存。`cargo check -p naxus-syntax` が速い）。
//!
//! ## LSP / コンパイラ共有の入口
//!
//! - `parse_source_file`, `load_program`, `resolve`, `check`
//! - 診断は `Diagnostic`（段階的に file / line / column を埋める）

mod lex;
mod parse;
mod program;
mod sem;

pub mod ast;
pub mod diagnostic;

pub use lex::lexer;
pub use parse::parser;
pub use program::{load, naming};
pub use sem::check;
pub use sem::di;
pub use sem::decorators::http::{synthetic_http_handle_method, HttpRoute};
pub use sem::decorators::{
    is_decorator_definition_class, registered_handler_names, DecoratorArtifacts, META_DECORATOR_NAME,
};
pub use sem::decorators::transactional::is_transactional_method;
pub use diagnostic::DiagnosticSeverity;
pub use sem::json::{
    coerce_field, coerce_json_object_to_struct, coerce_struct_field, parse_json_body_for_struct,
    parse_json_object, CoercedField, JsonAtom, JsonCoerceError, JsonFieldError,
};
pub use sem::generics::{monomorph_struct_decl, monomorph_struct_name};
pub use sem::pg_catalog::column_brand_type_name;
pub use sem::tuple::{tuple_field_name, tuple_monomorph_decl, tuple_monomorph_name, tuple_type_name_for_val, TUPLE_BUILTIN};
pub use sem::pg_query::{resolve_column_ref_on_table, resolve_table_handle_type};
pub use sem::layout;
pub use sem::pg_query::{
    is_compile_time_pg_chain_method, plan_pg_many_call, projection_struct_name,
    PgManyPlan,
};
pub use sem::types::{
    entry_run_return_type, extern_param_types, extern_return_type, infer_method_return,
    method_arg_assignable, method_param_types, method_return_type, struct_field_decl_type,
    nullable_inner, ValType,
    HTTP_HANDLE_METHOD, HTTP_REQUEST_STRUCT,
    HTTP_RESPONSE_STRUCT, HTTP_SERVE_METHOD,
};

pub use ast::Program;
pub use check::check;
pub use di::resolve;
pub use diagnostic::Diagnostic;
pub use layout::{format_di_graph, storage_report};
pub use load::load_program;
pub use parse::parse_source_file;