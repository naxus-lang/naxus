//! LLVM IR をテキストで生成（inkwell / ランタイム LLVM リンクなし）。

mod abi;
mod array;
mod async_flow;
mod builtin;
mod cleanup;
mod collection;
#[cfg(test)]
#[path = "compose.test.rs"]
mod compose_tests;
mod constants;
mod decimal;
mod di;
mod entry;
mod enums;
mod expression;
mod function;
#[cfg(test)]
#[path = "generic_factory.test.rs"]
mod generic_factory_tests;
#[cfg(test)]
#[path = "json_list.test.rs"]
mod json_list_tests;
mod memory;
mod module;
mod numeric;
mod object;
mod options;
mod output;
mod parallel;
#[cfg(test)]
#[path = "pg.test.rs"]
mod pg_tests;
mod reactive;
mod references;
mod scopes;
mod statement;
mod string;
mod types;

use di::{emit_bootstrap_main_arena, emit_bootstrap_main_stack, emit_lli_exit_wrapper};
use expression::{
    emit_builtin_map_method, format_float,
    operators::{fcmp_predicate, icmp_predicate},
};
use function::{FunctionEmitter, MethodContext};
use memory::allocate_value;
pub use module::emit_units;
use module::{
    classes::{emit_class_method, emit_class_methods},
    literals::{emit_string_literals, intern_string_literal},
    units,
};
use std::collections::HashMap;
use types::*;

use module::symbols::{init_symbol, method_symbol, type_symbol};
pub use options::{Entry, Output};
use scopes::{APP_SCOPE, ScopeFrame, emitted_providers};
pub use units::Partition;

use naxus_syntax::ast::{Block, ClassDecl, Expr, FunctionAst, Stmt, StructDecl, TopLevel};
use naxus_syntax::di::{ResolvedDi, provider_order};
use naxus_syntax::layout::arena_layout;
use naxus_syntax::synthetic_http_handle_method;
use naxus_syntax::{
    CheckedProgram, HTTP_RESPONSE_STRUCT, Numeric, ValType, extern_param_types, extern_return_type,
    is_transactional_method, method_arg_assignable, method_param_types, method_return_type,
    monomorph_struct_name, plan_const_query, struct_field_decl_type,
};

#[derive(Debug, Clone, Copy, Default)]
pub enum DiStorage {
    /// 既定: 1 回の `malloc` で DI 閉包を載せ、`run` 後に `free`。
    #[default]
    Arena,
    /// `naxus graph` で候補と判定されたときのみ `--di-stack` で選択可。
    Stack,
}

// LP64 profiles checked against Clang. Keep target selection independent of
// the partition count and reject unverified runtime ABIs.
pub fn target_header() -> Result<&'static str, String> {
    match (std::env::consts::ARCH, std::env::consts::OS) {
        ("aarch64", "macos") => Ok(
            "target datalayout = \"e-m:o-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-n32:64-S128-Fn32\"\ntarget triple = \"arm64-apple-darwin\"\n",
        ),
        ("x86_64", "macos") => Ok(
            "target datalayout = \"e-m:o-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128\"\ntarget triple = \"x86_64-apple-darwin\"\n",
        ),
        ("aarch64", "linux") => Ok(
            "target datalayout = \"e-m:e-p270:32:32-p271:32:32-p272:64:64-i8:8:32-i16:16:32-i64:64-i128:128-n32:64-S128-Fn32\"\ntarget triple = \"aarch64-unknown-linux-gnu\"\n",
        ),
        ("x86_64", "linux") => Ok(
            "target datalayout = \"e-m:e-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128\"\ntarget triple = \"x86_64-unknown-linux-gnu\"\n",
        ),
        _ => Err("このターゲットのランタイム ABI は未対応です".into()),
    }
}

#[cfg(test)]
fn emit_module(program: &naxus_syntax::Program, storage: DiStorage) -> Result<String, String> {
    let checked = naxus_syntax::analysis::analyze_program(program.clone(), |_| {}, |_| {})
        .map_err(|e| e.to_string())?;
    emit_checked(&checked, storage)
}

pub fn emit_checked(checked: &CheckedProgram, storage: DiStorage) -> Result<String, String> {
    Ok(
        emit_units(checked, storage, 1, Partition::Hash, Default::default())?
            .pop()
            .unwrap(),
    )
}

#[cfg(test)]
fn workspace() -> &'static std::path::Path {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .parent()
        .unwrap()
}
