# Program loading

## load

Follow reachable imports from the entry file. Register declarations in traversal order even when parsing in parallel.

- Implementation · [Source loader](mod.rs), [Traversal](graph.rs), [Paths](imports.rs), [Workers](parallel.rs)
- Tests · [Imports](../../../tests/official_imports.spec.rs), [Generated projects](../../../../../../scripts/architecture/test-frontend.py)
- [ADR 0080](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0080-hierarchical-manifest.md)
