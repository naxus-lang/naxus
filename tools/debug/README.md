# Browser debugger

Build the [self-hosted development SDK](../../README.md#self-hosted-development-workspace).
The SDK builds the debugger from its Naxus entry point. In the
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

## Browser commands

In [store](../../compiler/examples/store/), start `naxus debug --headless`
or omit `--headless` for a visible window. Both use JSON Lines and include
component, state and network observation. Keep stdin open. After the
`ready` event, send one request at a time using its generation and epoch.

```jsonl
{"id":1,"command":"wait","selector":"#search input","condition":"visible"}
{"id":2,"command":"fill","selector":"#search input","text":"東京","generation":1,"epoch":1,"operationId":1}
{"id":3,"command":"assert","selector":"#search li","condition":"count","expected":1}
{"id":4,"command":"diff"}
{"id":5,"command":"quit"}
```

Use `wait` for asynchronous results. Match responses by ID even when a
breakpoint interrupts input. Choose increasing operation IDs across reloads.
Check the outcome before retrying an interrupted command. Use a separate
process per independent session. Each owns a temporary profile and server.

The [browser helper](browser/browser.js) runs in an isolated world.
Use test data only. The debugger limits intercepted requests to the dev
origin. Only enable `--api-port PORT` for a trusted HTTP test API on
127.0.0.1. This is a per-target restriction, not a system firewall.
Legacy `--stdio` sessions keep the previous observation and network behavior.
See the [command reference](https://github.com/naxus-lang/naxus-docs/blob/main/tooling/cli.md#ブラウザ操作と通信).

## Component lifetime

Start `naxus debug --stdio --components` in the [site example](../../compiler/examples/site/).
After the home page appears, request its ownership tree.

```json
{"id":1,"command":"components"}
```

Use the returned `epoch` and `sequence` as the cursor. If they are 1 and
10, open the second navigation link and request the subsequent events.

```json
{"id":2,"command":"componentHistory","epoch":1,"after":10,"limit":100}
```

The shell and appearance control survive. The old screen and its children
are destroyed. Returning home creates new instances. Both commands work at
a breakpoint and report the events received so far. A full reload starts a
new epoch even when the build generation stays the same. See the
[contract](https://github.com/naxus-lang/naxus-docs/blob/main/tooling/cli.md#コンポーネントの親子関係と生存期間)
for pagination, incomplete streams and ID scope.

## State and rendering

Run `naxus debug --stdio --trace-state` in the [city search example](../../compiler/examples/store/).
This enables component history too. After the initial render, send the first
request. Paste 東京, then replace it with 大阪 in the dedicated tab. Send the
second request and use the returned Action ID in the third.

```jsonl
{"id":1,"command":"stores"}
{"id":2,"command":"actionHistory","after":0}
{"id":3,"command":"traceHistory","actionId":2}
```

The list changes and the count is evaluated but stays equal. The count
subscriber receives no update. The count text has no `domWrite`. Several
Actions can share a flush. Use `next` as the next `after` even on empty
filtered pages. Re-read an in-progress Action after resuming. The
[contract](https://github.com/naxus-lang/naxus-docs/blob/main/tooling/cli.md#状態と描画)
covers failures, retention and page changes.

[State tracing](src/features/trace/) validates the [observer](browser/state.js)
packets and resolves slots from the loaded module's map. It retains 4,096
Action summaries and 16,384 events independently of live subscriptions.
The observer gets no input, payload, exception text, row key or DOM handle.

## Boundaries

- [Session](src/features/session/) owns CDP request IDs, events and JSON Lines.
  [Protocol](src/features/session/protocol.nx) starts the SDK dev server
  and an isolated Chrome through [RecordPipes](../../compiler/packages/@naxus/process/record-pipes.nx).
  The debugger uses [LoopbackSocket](../../compiler/packages/@naxus/io/loopback-socket.nx) to fetch maps.
  The browser pipe is NUL-delimited. No browser debugging port is opened.
- [Mapping](src/features/source-map/) fetches the versioned map from the
  local server using the script's SourceMap header reported by Chrome.
  It decodes the v3 mappings emitted by [dev](../dev/), one segment per
  mapped line. It does not load arbitrary URLs or read local source files.
- [Components](src/features/components/) combines declarations from that
  map with lifecycle records from the [observer](browser/components.js).
  Observation begins before navigation when enabled. The observer assigns
  IDs to opaque tokens in a WeakMap. It never receives the component,
  its State, a DOM node or a callback. Only the latest 4,096 events are
  retained. The live set is independent of that limit.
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
Run `python3 -B compiler/scripts/bootstrap/test-component-debug.py "$DEST"`
for component ownership, failures, history and reloads. Compare two local
SDKs with `python3 -B compiler/scripts/bootstrap/measure-components.py "$SEED" "$DEST" /tmp/components.json`.

Run `python3 -B compiler/scripts/bootstrap/test-state-debug.py "$DEST"`
for Store and render tracing. Compare the previous SDK and the candidate with
`python3 -B compiler/scripts/bootstrap/measure-components.py "$SEED" "$DEST" /tmp/trace.json --state --runs 240 --warmup 12`.

Run `python3 -B compiler/scripts/bootstrap/test-browser-debug.py "$DEST"` for
product-driven Chrome input, independent DOM and server observations, pause
handling, replay after a fix and history limits. Append `headed` for the
visible window smoke test.
