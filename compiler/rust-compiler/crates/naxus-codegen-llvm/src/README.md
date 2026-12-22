# LLVM code generation

## numeric

Select native integer instructions using the numeric type from analysis.

- Implementation · [Instructions](numeric.rs), [Predicates](expression/operators.rs)
- Tests · [Integer IR](../tests/numeric.spec.rs)
- [ADR 0048](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0048-fixed-width-numbers.md)

## overload

Reuse the recorded symbol against the current class, with ordinary method selection for generated calls.

- Implementation · [Instance calls](object.rs), [Method context](module/classes.rs)
- Tests · [Generated objects](object.test.rs), [Overloads](../../naxus-syntax/tests/analysis.spec.rs)
- [ADR 0039](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0039-method-overloads.md), [ADR 0082](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0082-compiler-boundaries.md)

## di

Emit provider initialization and optionally fold constant methods for a single native arena module.

- Implementation · [Initialization](di.rs), [Folding](constants.rs)
- Tests · [Constants](constants.test.rs), [Scopes](scopes.test.rs)
- [ADR 0071](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0071-di-constant-folding.md)

## layout

Use checked field offsets for LP64 C calls and synthesize runtime object layouts on demand.

- Implementation · [ABI](abi.rs), [Objects](object.rs), [Fields](types.rs)
- Tests · [Object layouts](object.test.rs), [C calls](../../naxus-syntax/tests/c_abi.spec.rs)
- [ADR 0063](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0063-value-layout.md), [ADR 0067](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0067-c-abi.md)
