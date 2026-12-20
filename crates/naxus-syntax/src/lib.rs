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

pub mod analysis;
pub mod ast;
pub mod diagnostic;
#[cfg(feature = "editor")]
pub mod editor;
pub mod manifest;

pub use analysis::CheckedProgram;
pub use diagnostic::DiagnosticSeverity;
pub use lex::lexer;
pub use parse::parser;
pub use program::{load, naming};
pub use sem::array::{ArrayElement, sequence_type};
pub use sem::check;
pub use sem::const_query::{ConstQueryPlan, plan_const_query};
pub use sem::decimal::rounding_mode;
pub use sem::decorators::http::{HttpRoute, synthetic_http_handle_method};
pub use sem::decorators::transactional::{TransactionSpec, is_transactional_method};
pub use sem::decorators::{
    CallComposition, DecoratorArtifacts, META_DECORATOR_NAME, is_decorator_definition_class,
    registered_handler_names,
};
pub use sem::di;
pub use sem::ffi::slot as c_handle_slot;
pub use sem::generic_factory_value;
pub use sem::generics::{monomorph_struct_decl, monomorph_struct_name};
pub use sem::json::{
    CoercedField, JsonAtom, JsonCoerceError, JsonFieldError, coerce_field,
    coerce_json_object_to_struct, coerce_struct_field, parse_json_body_for_struct,
    parse_json_object,
};
pub use sem::layout;
pub use sem::numeric::Numeric;
pub use sem::object::{object_field_type, object_layout_fields, returns_receiver, runtime_object};
pub use sem::overload::select_method;
pub use sem::ownership;
pub use sem::parallel;
pub use sem::references::operation as reference_operation;
pub use sem::resume;
pub use sem::string::StringMethod;

pub use sem::types::{
    HTTP_HANDLE_METHOD, HTTP_REQUEST_STRUCT, HTTP_RESPONSE_STRUCT, HTTP_SERVE_METHOD, ValType,
    entry_run_return_type, extern_param_types, extern_return_type, infer_method_return,
    json_list_element, method_arg_assignable, method_decl_return_type, method_param_types,
    method_return_type, nullable_inner, resolve_type_ref, struct_field_decl_type, view_field_type,
};

pub use ast::Program;
pub use check::check;
pub use di::resolve;
pub use diagnostic::Diagnostic;
pub use layout::{format_di_graph, storage_report};
pub use load::load_program;
pub use parse::parse_source_file;

pub mod testing;
pub mod visit;
