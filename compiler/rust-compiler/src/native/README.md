# native

## native

Find the SDK and emit a native object from LLVM IR. Keep project profiles and output ownership in the driver and project modules.

- Implementation · [Link](mod.rs), [SDK](sdk.rs), [LLVM bridge](llvm.rs), [Object ABI](../../../backend/llvm/src/llvm.c)
- Tests · [SDK and CC override](../../../../.github/scripts/release/test-m25.py)
- [ADR 0079](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0079-sdk-llvm.md)

## runtime

Select runtime units from IR before probing the host for OpenSSL or libpq. Keep unknown async operations conservative.

- Implementation · [IR selection](runtime/plan.rs), [Library lookup](runtime/mod.rs), [Split AOT](../../../scripts/split_build.py), [Async ABI](../../../runtime/naxus_async.h)
- Tests · [Selection](runtime/plan.test.rs), [Split parity](../../../scripts/architecture/test-runtime.py), [AOT](../../../scripts/check-split.py)
- [ADR 0082](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0082-compiler-boundaries.md), [ADR 0083](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0083-runtime-migration.md)
