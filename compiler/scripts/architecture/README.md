# Finding a compiler feature

Run `mise run structure` at the repository root. Select a feature with
`mise run structure -- async_flow` or a package with
`mise run structure -- --package naxus-syntax`. Append `--json` to either query.
Feature results list only the entry points chosen by the maintainers. A package
query counts implementation files per directory and lists adjacent unit test
files and Cargo spec targets. Inline test functions stay in their source files.

## Narrow a feature query

```sh
mise run structure -- numeric --package naxus-syntax
mise run structure -- async_flow --tests
mise run structure -- parse_jobs --implementation
mise run structure -- parse_jobs --adr --json
```

A feature accepts one package and at most one link filter. A package without
that feature is an error. Each result keeps its purpose and package. Text
shows the README link label next to its target and shortens ADR URLs to
sibling paths. JSON keeps the original path and URL arrays. For each returned
kind, `roles[kind][i]` describes `entry[kind][i]` within that entry.

## Maintain a feature guide

[Inventory collection](inventory.py) reads Cargo metadata, directories and
feature sections in `src/**/README.md` under each workspace package.
[Selection and display](structure.py) need no compiler build or index.
Use a `## snake_case` heading for each feature, then one line describing the
responsibility. Link to implementation files, tests and at least one compiler
ADR. Use the same heading in multiple crates to connect their entries.
Choose labels that distinguish the responsibility of each path, such as
integer widths versus shift diagnostics. Link the ADR defining a limit as
well as the ADR describing the layer that enforces it.
See the [async lowering guide](../../rust-compiler/crates/naxus-syntax/src/sem/async_flow/README.md)
and the [LLVM guide](../../rust-compiler/crates/naxus-codegen-llvm/src/async_flow/README.md).

`mise run check-architecture` validates local file links, checks ADR filenames
against a sibling `naxus-docs` checkout when available and checks the URL form
otherwise. It also checks workspace dependency direction, spec registration,
adjacent Rust test module paths, parser test discovery and runtime link parity.
