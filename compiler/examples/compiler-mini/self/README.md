# Naxus parser written in Naxus

The parser reads one `input.nx` in its working directory. It can read every implementation
file in [src](src), including the parser itself. It parses import declarations without
loading dependencies. This example shares the compiler's syntax implementation and its workspace dependency on
`tooling`. Run `naxus check examples/compiler-mini/self/src/main.nx` from the compiler
directory. The parser test harness uses `naxus.toml.in` in an isolated workspace for standalone builds.

## Where to change a rule

| Rule | Implementation | Check |
|---|---|---|
| Keywords, literals, scalar offsets | [lexer.nx](../../../src/syntax/lexer/lexer.nx), [token-kind.nx](../../../src/syntax/lexer/token-kind.nx) | [lexer.test.nx](../../../src/syntax/lexer/lexer.test.nx) |
| Imports, declarations, types | [parse-session.nx](../../../src/syntax/parser/parse-session.nx) from `sourceFile` through `method` | [parser.test.nx](../../../src/syntax/parser/parser.test.nx) |
| Control flow, expressions | `statement`, `expression`, `binary` and `primary` in the same session | [grammar cases](../../../scripts/self_hosting/cases.py) |
| Node edges and printed tags | [node.nx](../../../src/syntax/ast/node.nx), [node-kind.nx](../../../src/syntax/ast/node-kind.nx), [main.nx](src/main.nx) | [decoder](../../../scripts/self_hosting/tree.py), [CLI spec](spec/cli/parse.spec.nx) |
| Reference output | [tokens](../../../rust-compiler/crates/naxus-syntax/examples/syntax-dump.rs), [declarations](../../../rust-compiler/crates/naxus-syntax/examples/syntax_dump/mod.rs), [statements and expressions](../../../rust-compiler/crates/naxus-syntax/examples/syntax_dump/body.rs) | [comparison runner](../../../scripts/check-self-hosting.py) |

Tokens use half-open Unicode scalar ranges. Each parse has a fresh session.
Child indices precede their parent. The last node is the root. A `File` pairs an
ordered import sequence with a declaration. Without imports, the declaration is the root.
`Sequence` appends its right child to the list on the left. `-1` marks an absent edge.
The decoder checks indices and reachability, then compares ordered events from the two trees.
Rust folds unary signs and represents fields, injected parameters and methods separately.

## Check from the compiler repository root

```sh
mise run check-parser-project
mise run check-self-hosting -- --tokens-only
mise run check-self-hosting
mise run check-self-hosting-generated
```

The comparison discovers imports from this example and the [compiler](../../../README.md)
with `syntax-dump --sources`. Every reachable file is a separate parser input.
The last command also reads the ten original files from Git commit `1991c10`
and adds 1,000 generated inputs with seed 1500. It requires that commit locally.
To build both project profiles with a separate SDK, run
`mise run check-self-hosting -- --compiler /path/to/bin/naxus --project-only --alpha-inputs --generated 1000`.
This uses the current Rust reference and skips the separately instrumented runtime.

The supported subset includes ASCII identifiers, signed-range decimal integers,
floating-point literals, quoted strings, imports, simple enum and struct declarations,
classes and objects, decorators, empty constructor bodies, named types with type
arguments, fixed array lengths, loops, matches, assignments, indexing, named initializers
with optional trailing commas, and resource types and functions in native extern blocks.
Full language coverage, name resolution, type checking and bootstrapping the whole
compiler remain outside this parser. Unsupported reference output is a test failure.
