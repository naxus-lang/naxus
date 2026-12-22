# naxus-syntax

The compiler and language server share this crate. It builds without LLVM.
Start with the [public entry points](src/lib.rs) and follow the row for the change.

| Task | Implementation | Test |
|---|---|---|
| Parse a file or an unfinished expression | [Lexer](src/lex/lexer.rs), [parser](src/parse/parser/mod.rs), [completion](src/parse/parser/completion.rs) | [Parser tests](src/parse/parser/parser.test.rs) |
| Follow imports from `main.nx` | [Path resolution](src/program/load/imports.rs), [traversal](src/program/load/graph.rs), [parallel input](src/program/load/parallel.rs) | [Official imports](tests/official_imports.spec.rs) |
| Resolve providers and lifetimes | [DI](src/sem/di/mod.rs), [dependencies](src/sem/di/dependencies.rs), [scopes](src/sem/di/scopes.rs) | [DI scopes](tests/di_scopes.spec.rs) |
| Check a statement or infer a type | [Check order](src/sem/check/mod.rs), [statements](src/sem/check/statement.rs), [expressions](src/sem/types/expression.rs), [binary operators](src/sem/types/binary.rs) | [Primitives](tests/primitives.spec.rs), [ownership](tests/ownership.spec.rs) |
| Resolve a call | [Method calls](src/sem/types/method_call.rs), [overloads](src/sem/overload/mod.rs), [instantiations](src/sem/check/instances.rs) | [Analysis](tests/analysis.spec.rs), [generic methods](tests/generic_methods.spec.rs) |
| Lower async methods and subscriptions | [Async lowering](src/sem/async_flow/mod.rs), [checkpoints](src/sem/async_flow/resume.rs), [scheduling](src/sem/async_flow/schedule.rs), [subscriptions](src/sem/async_flow/reactive/subscription.rs) | [Checkpoints](src/sem/async_flow/resume.test.rs), [flow](tests/flow.spec.rs), `mise run check-m23` |
| Resolve editor symbols or build a test program | [Editor index](src/editor/index.rs), [test suite](src/testing/mod.rs) | [Editor tests](src/editor/editor.test.rs), `mise run check-parser-project` |

[Analysis](src/analysis/mod.rs) runs loading, DI resolution and checking. Graph
inspection can stop after DI resolution. A successful check keeps the original
program and the lowered declarations together. Look up an overload by receiver
class, method name and concrete argument types. Specializations can share a
source location. Call `select_method` if there is no recorded target.

From the compiler root, run `mise exec -- cargo test -p naxus-syntax --features editor --locked`.
`mise run check-architecture` compiles the grammar in isolation and verifies test
registration. `mise run check-frontend` runs malformed and generated inputs in
separate processes with a timeout. See the [compiler checks](../../../README.md#development)
for comparison with an Alpha SDK.
