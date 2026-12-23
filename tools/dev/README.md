# Browser development server

Build the [self-hosted development SDK](../../README.md#self-hosted-development-workspace).
Its `build_dev` step links the Naxus tool with the private `NAXUS_DEV` host.
A standalone workspace build without that host cannot listen on a socket.
Run `naxus dev` from the [browser example](../../compiler/examples/browser/).
Use `--port 0` for an available loopback port.

## Request and build lifetime

- [App](src/main.nx) serializes builds and requests. [Watch](src/watch.nx)
  compares content hashes and tracks the current import graph. During
  recovery it also looks for newly created local sources and manifests.
- [Rebuild](src/rebuild.nx) invokes the SDK compiler with
  `build --js-positions`. The private stdout stream uses one field per line.
  A source record contains a path and digest. A file record selects the
  zero-based source index for the next instruction ranges. Each range stores
  the first instruction, exclusive end and source offset. A generated record
  gives an instruction and body offset. The prefix length accounts for state
  and runtime helpers. The final artifact record contains the output path
  and digest. Diagnostics on failure do not publish a generation.
- [Positions](src/positions.nx) keeps the first, most specific origin for
  each instruction. [SourceMap](src/source-map.nx) converts Unicode scalar
  offsets into line numbers and UTF-16 columns, then encodes signed deltas.
  Generated-only helpers have no source entry.
- [Routes](src/routes.nx) serves the [published snapshot](src/snapshot.nx)
  through [Loopback](src/loopback.nx). Only the HTML response loads the
  polling script. Source maps include original source text and stay in memory.
  The application module is served byte for byte. The previous map remains
  available across one further publication.

Run `python3 -B compiler/scripts/bootstrap/test-dev.py "$DEST"` from the
repository root with Chrome installed. The test edits a temporary project,
keeps the same tab open and independently decodes the served map.

## Debug symbols

The private build stream also carries method (instruction and source name),
parameter (local slot, name, type and incoming slot), binding (local slot,
name, type and lexical depth) and unbind (slot and exclusive end) records.
The [symbol table](src/symbol.nx) follows declaration order. Mapped declaration
points can have a fifth, delta-encoded name field. The version 3 map includes
an optional `x_naxus` object. Its `slots` are parallel to mapping segments,
and its `symbols` are parallel to `names`. A method starts a new group.
A zero end means the enclosing method's end. The [debugger](../debug/)
uses the extension to distinguish incoming arguments from mutable copies,
and to exclude out-of-scope bindings even if the generated JS retains them.
