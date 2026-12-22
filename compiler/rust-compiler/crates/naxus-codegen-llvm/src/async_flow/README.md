# LLVM task emission

## async_flow

Decode shared checkpoints, emit the native queue and attach cleanup to failure paths for the enclosing group.

- Implementation · [Resume](resume.rs), [Queue](queue.rs), [Frames](frames.rs), [Events](events.rs), [Group state](mod.rs), [Drops](../cleanup.rs)
- Tests · [Malformed operands and nesting](resume.test.rs), [Execution](../../../../../scripts/check-m22.py), [I/O](../../../../../scripts/check-m225.py)
- [ADR 0073](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0073-lexical-functions-and-async.md), [ADR 0074](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0074-async-io-and-cancellation.md)
