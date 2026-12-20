# driver

## artifact

Publish complete outputs and invalidate cached IR independently of command parsing.

- Implementation · [Compilation](compile.rs), [Publication](artifact/publish.rs), [Cache](incremental/mod.rs)
- Tests · [Rollback](artifact/publish.test.rs), [Invalidation](../../scripts/architecture/check-build-id.py)
- [ADR 0082](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0082-compiler-boundaries.md)

## parse_jobs

The loader sets the worker limit. The CLI validates it before selecting parallel input. The standalone SDK helper mirrors it.

- Implementation · [Limit](../../crates/naxus-syntax/src/program/load/parallel.rs), [Help](../cli/args.rs), [Arguments](../cli/commands/compile.rs), [Input](input.rs), [Split AOT](../../scripts/split_build.py)
- Tests · [Loader](../../crates/naxus-syntax/spec/analysis.spec.rs), [CLI and split AOT](../../scripts/architecture/test-jobs.py)
- [ADR 0082](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0082-compiler-boundaries.md)
