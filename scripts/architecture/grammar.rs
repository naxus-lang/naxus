//! Compile the real grammar in isolation. A dependency on loading, semantic
//! analysis or a backend must fail here even if the workspace still builds.
#[path = "../../rust-compiler/crates/naxus-syntax/src/ast/mod.rs"]
pub mod ast;
#[path = "../../rust-compiler/crates/naxus-syntax/src/lex/mod.rs"]
pub mod lex;
#[path = "../../rust-compiler/crates/naxus-syntax/src/parse/mod.rs"]
pub mod parse;
pub use lex::lexer;
