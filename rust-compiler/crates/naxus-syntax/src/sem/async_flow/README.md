# Async lowering

## async_flow

Create named checkpoints for each task and assign the parent continuation when inlining a nested group.

- Implementation · [Resume operands](resume.rs), [Schedule](schedule.rs), [Parent](groups.rs), [Checkpoints](inline.rs)
- Tests · [Operand order and nesting](resume.test.rs), [Flow](../../../tests/flow.spec.rs)
- [ADR 0073](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0073-lexical-functions-and-async.md), [ADR 0074](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0074-async-io-and-cancellation.md)
