# Rust compiler

This Cargo package builds the current SDK CLI and the Stage 0 compiler.
Run `mise run build` and `cargo test --workspace --locked` from the repository root.
The workspace manifest, lockfile and target directory remain there.

- [CLI](src/cli/) and [driver](src/driver/) handle commands and build outputs.
- [naxus-syntax](crates/naxus-syntax/README.md) is shared with the sibling LSP.
- [naxus-codegen-llvm](crates/naxus-codegen-llvm/src/) generates textual LLVM IR.
- [Native loading](src/native/llvm.rs) checks the [private LLVM ABI](../backend/llvm/README.md).

Each package registers its external `tests/*.spec.rs` in Cargo.toml.
Unit tests live next to the implementation. The [self-hosted compiler](../naxus-compiler/README.md)
uses its own parser, analysis and code generator.
