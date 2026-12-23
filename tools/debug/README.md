# Browser debugger

Build the [self-hosted development SDK](../../README.md#self-hosted-development-workspace).
The SDK links this Naxus entry point with a private macOS host. In the
[browser example](../../compiler/examples/browser/) run:

```sh
"$DEST/bin/naxus" debug --stdio
```

Wait for the JSON Lines `ready` event. Send the following line to the same
process, then enter 京 in Chrome.

```json
{"id":1,"command":"break","file":"main.nx","line":10,"column":46}
```

After the `paused` event, issue `stepInto`, `stack`, `variables`, `stepOver`,
`stepOut` or `continue` with new numeric request IDs. Wait for a new pause
before inspecting the next frame. Send `{"id":9,"command":"quit"}` to exit.
See the [CLI contract](https://github.com/naxus-lang/naxus-docs/blob/main/tooling/cli.md#ブラウザデバッガー)
for the events, lifetime and restrictions.

## Boundaries

- [Session](src/features/session/) owns CDP request IDs, events and JSON Lines.
  [The host](../../compiler/runtime/naxus_debug.h) spawns only the SDK dev server
  and an isolated Chrome, multiplexes pipes and provides loopback I/O.
  The browser pipe is NUL-delimited. No browser debugging port is opened.
- [Mapping](src/features/source-map/) fetches the versioned map from the
  local server using the script's SourceMap header reported by Chrome.
  It decodes the v3 mappings emitted by [dev](../dev/), one segment per
  mapped line. It does not load arbitrary URLs or read local source files.
- [Breakpoints](src/features/breakpoints/) retain source requests while
  replacing script-specific handles. A resolved Chrome location must map back
  to the chosen point. [Stepping](src/features/stepping/) bounds automatic
  stepping across helpers and duplicate points.
- [Stack](src/features/stack/) and [variables](src/features/variables/) use
  only paused call frames and own local/block properties. Method and binding
  identity comes from the compiler, never from guessing based on values.
  No arbitrary JavaScript evaluation is exposed.

Run `python3 -B compiler/scripts/bootstrap/test-debug.py "$DEST"` at the
repository root. The temporary HTML fixture supplies input and reads the DOM.
The test uses only the product CLI to debug. Node.js and MCP are unnecessary.
