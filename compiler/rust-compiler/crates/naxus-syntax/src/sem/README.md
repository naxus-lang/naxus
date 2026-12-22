# Shared semantic analysis

## numeric

Check integer widths and shift diagnostics for both the CLI and editor.

- Implementation · [Integer widths](numeric.rs), [Binary operators and shift diagnostics](types/binary.rs)
- Tests · [Primitive boundaries](../../tests/primitives.spec.rs)
- [ADR 0048](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0048-fixed-width-numbers.md)

## overload

Record successful overload selections by concrete receiver, method and argument types for one analysis.

- Implementation · [Selection](overload/mod.rs), [Recorded calls](overload/resolved.rs), [Checked program](../analysis/mod.rs)
- Tests · [Selections](../../tests/analysis.spec.rs), [Specialization](../../tests/generic_methods.spec.rs)
- [ADR 0039](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0039-method-overloads.md), [ADR 0082](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0082-compiler-boundaries.md)

## di

Resolve providers, dependencies and lifetime constraints before calculating storage.

- Implementation · [Providers](di/mod.rs), [Dependencies](di/dependencies.rs), [Scopes](di/scopes.rs)
- Tests · [DI scopes](../../tests/di_scopes.spec.rs)
- [ADR 0001](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0001-compile-time-di.md), [ADR 0082](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0082-compiler-boundaries.md)

## layout

Compute value layout and provider offsets. Revisit native pointer widths before adding a JavaScript target.

- Implementation · [Fields](layout/value.rs), [Providers](layout/di.rs)
- Tests · [Value layout](../../tests/layout.spec.rs)
- [ADR 0063](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0063-value-layout.md)
