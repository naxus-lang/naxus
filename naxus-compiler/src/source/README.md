## load

Resolve relative and official imports from a source entry and retain declaration spans and reverse references.

The graph stores one contiguous token range per file. For a lookup, use `tokenCount` and `tokenAt` with a file-local index. For imports, follow `firstImport` and `nextImport` to visit a single file's bindings in source order even when recursive loads interleave edges.

When checking method bodies, `tokenWords` slices the original source in token order. This lets the Unicode cursor advance once while later lookups use file-local token indices. Editor queries use individual tokens and do not construct the list of words.

- [CLI](../cli/cli.nx), [Driver](../driver/compiler-driver.nx), [Analysis](../analysis/analysis.nx), [Diagnostics](../diagnostic/diagnostic.nx), [Rendering](../cli/diagnostic-renderer.nx), [Traversal](loader.nx), [Graph](source-graph.nx), [Canonical paths](../../../packages/@naxus/path/path.nx)
- [Resolution](loader.test.nx), [Arguments](../../spec/cli/arguments.spec.nx), [Project comparison](../../../scripts/bootstrap/test-project.py)
- [ADR 0084](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0084-compiler-bootstrap.md)
