# Browser development server

Build the [self-hosted development SDK](../../README.md#self-hosted-development-workspace).
The server listens through [LoopbackSocket](../../compiler/packages/@naxus/io/loopback-socket.nx).
The SDK builds the same Naxus entry point as the workspace.
Run `naxus debug` from the [Web screens example](../../compiler/examples/web-screens/).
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
  and digest. With no screens the first successful build hands off to the
  Native executable. Removing the last screen withdraws the module and
  maps. Diagnostics on failure do not publish a generation.
- [Positions](../../tooling/src/text/positions.nx) keeps the first, most specific origin for
  each instruction. [SourceMap](../../tooling/src/text/source-map.nx) converts Unicode scalar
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

With position output enabled, each reachable component contributes a
`component` record with its file number and declaration name. The map's
`x_naxus.components` associates generated factory names with these names
for this one build. Runtime instance IDs belong to the debugger session.

## Hot Module Replacement

`naxus debug` automatically updates isolated text in fixed elements in the
[site example](../../compiler/examples/site/). Keep the standard module tag
with `src="/out/debug/main.mjs"` or `src="./out/debug/main.mjs"`. Unsupported
entry markup and applications with server routes use the reload script.
The debugger launches the private server in reload mode to rebind breakpoints.

- Each private `literal` record has six fields in order. They are the declaring
  source path, template path, template part index, module slot, and the start
  and length of the text in Unicode scalars.
- [HotUpdates](src/hot-updates.nx) compares the declaring paths and checked
  positions, slot layout, remaining HTML segments and other inputs. Each
  successful publication can replace only its immediate predecessor.
- [HotRoutes](src/hot-routes.nx) pins the module and its map to the server
  session and generation. [HotState](src/hot-state.nx) retains up to 128
  generations of maps. A document reloads before applying its 128th update.
- The SDK bundles [literals.js](browser/literals.js) and [client.js](browser/client.js)
  into `lib/naxus-hmr.js`. The page installs the private hook before the
  application starts. Each view owns the cleanup of its text references.
  Updating the definition also affects future mounts. A failed update
  rolls back writes and reloads the page.

Run the live Chrome tests and the alternating comparison from the repository
root. Supply the previous SDK as `SEED` and the new SDK as `DEST`.

```sh
python3 -B compiler/scripts/bootstrap/test-hmr.py "$DEST"
python3 -B compiler/scripts/bootstrap/measure-hmr.py "$SEED" /tmp/naxus-hmr.json --candidate "$DEST"
```
