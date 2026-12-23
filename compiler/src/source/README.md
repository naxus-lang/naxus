## load

Resolve relative and official imports from a source entry and retain declaration spans and reverse references.

[EditorSource](editor-source.nx) repairs an incomplete member only for completion
and selects an unambiguous dependency for navigation. [SourceParser](source-parser.nx)
handles ordinary parsing, worker trees and syntax reuse. Suites always use
their own grammar. [Loader](loader.nx) resolves imports and updates the graph.

A source graph maps each exact input spelling to a canonical file ID. A new
spelling always goes through path resolution. Once it resolves to a completed
file, subsequent imports with the same spelling reuse the ID for this graph.
An unfinished file still reaches cycle detection. Multiple aliases share one
ID, so input positions and file IDs must be tracked separately.

The graph stores one contiguous token range per file. For a lookup, use `tokenCount` and `tokenAt` with a file-local index. For imports, follow `firstImport` and `nextImport` to visit a single file's bindings in source order even when recursive loads interleave edges.

When checking method bodies, `tokenWords` slices the original source in token order. This lets the Unicode cursor advance once while later lookups use file-local token indices. Editor queries use individual tokens and do not construct the list of words.

- [CLI](../cli/cli.nx), [Driver](../driver/compiler-driver.nx), [Analysis](../analysis/analysis.nx), [Diagnostics](../diagnostic/diagnostic.nx), [Rendering](../diagnostic/diagnostic-renderer.nx), [Traversal](loader.nx), [Graph](source-graph.nx), [Canonical paths](../../packages/@naxus/path/path.nx)
- [Resolution](loader.test.nx), [Arguments](../../spec/cli/arguments.spec.nx), [Project comparison](../../scripts/bootstrap/test-project.py)
- [ADR 0084](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0084-compiler-bootstrap.md)
