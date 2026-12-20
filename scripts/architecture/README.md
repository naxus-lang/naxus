# Finding a compiler feature

Run `mise run structure` at the repository root. Select a feature with
`mise run structure -- async_flow` or a package with
`mise run structure -- --package naxus-syntax`. Append `--json` to either query.
Feature results list only the entry points chosen by the maintainers. A package
query counts implementation files per directory and lists adjacent unit test
files and Cargo spec targets. Inline test functions stay in their source files.

[Inventory collection](inventory.py) reads Cargo metadata, directories and
feature sections in `src/**/README.md` under each workspace package.
[Selection and display](structure.py) need no compiler build or index.
Use a `## snake_case` heading for each feature, then one line describing the
responsibility. Link to implementation files, tests and at least one compiler
ADR. Use the same heading in multiple crates to connect their entries.
See the [async lowering guide](../../crates/naxus-syntax/src/sem/async_flow/README.md)
and the [LLVM guide](../../crates/naxus-codegen-llvm/src/async_flow/README.md).

`mise run check-architecture` validates local file links, checks ADR filenames
against a sibling `naxus-docs` checkout when available and checks the URL form
otherwise. It also checks workspace dependency direction, spec registration,
adjacent Rust test module paths, parser test discovery and runtime link parity.
