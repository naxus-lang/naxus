# Compiler commands

## diagnostic

Format CLI diagnostics and return failure to the caller. Shared language rules and source locations belong to the syntax crate.

- Implementation · [Reporting](diagnostic.rs), [Check](commands/check.rs)
- Tests · [CLI diagnostics](../../tests/frontend.spec.rs)
- [ADR 0082](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0082-compiler-boundaries.md)
