# Naxus compiler in Naxus

The [driver](src/driver/compiler-driver.nx) and editor share a
[front end](src/driver/front-end.nx). [Build options](src/cli/build-options.nx)
and editor input are prepared separately. The front end owns the graph and
diagnostics for one request. It calls [analysis](src/analysis/analysis.nx),
renders queries and fingerprints cached main entries and selected workspace imports.
The driver keeps checked values alive through emission. The daemon can reuse
syntax and inferred public member bounds. The one-shot CLI can also restore checked method
bodies from disk. [IR output](src/driver/ir-output.nx) validates the output
before replacement. [Test builds](src/driver/test-build.nx) own coverage probes.
 The [parser example](examples/compiler-mini/self/README.md)
imports this compiler’s [syntax implementation](src/syntax/).
The [source graph](src/source/source-graph.nx) owns token and node ranges for
one compilation. It indexes paths, declarations and imports. A repeated input
path can reuse a completed load. A new spelling still goes through canonical
path resolution, including symlinks. The loader checks unfinished dependencies
for cycles. The import chains preserve source order independently of lookup.

The [template checker](src/template/) attaches external HTML to the request
after resolving the Naxus import graph. It keeps scalar ranges and resolved
uses separate from the common instruction stream. The [browser schema](packages/@naxus/browser/template.types)
defines the supported targets. The [search example](examples/templates/)
and [SDK tests](scripts/bootstrap/test-templates.py) cover the static checks.

[Analysis](src/analysis/analysis.nx) exposes loading and semantic checking
as separate phases over a caller-owned graph. The [driver policy](src/driver/analysis-policy.nx)
selects the last phase for CLI and editor requests. Load failures already
have loader output. The driver renders semantic diagnostics once, after
checking. Each request starts with fresh semantic state and can borrow
the syntax cache.

Semantic passes read file-local copies without parsing again. Small service
files extract token text on demand. Large member tables use an additional
index for point lookups by owner and name. All lookup chains compare full
keys and preserve declaration precedence. The [diagnostic renderer](src/diagnostic/diagnostic-renderer.nx)
formats semantic diagnostics in the original order.
The [signature index](src/semantic/body/signature-index.nx) belongs to one
semantic pass. It preserves overload order and retains inferred fields already
visible to the caller. The compiler CLI opts into thread-local storage for
immutable strings on macOS. Keep pooled values on the compiler thread. Parse
workers run in their own processes. Small strings can use up to 32 MiB of
scratch storage. Strings of 256 KiB or more use separate allocations. The
compiler tracks up to 16 such strings for sharing. When either limit is
reached, additional strings use ordinary ownership.

In the development SDK, run `naxus compile src/main.nx --timings -o out.ll`
with a fresh destination to measure loading, semantic analysis and IR generation
in nanoseconds. Use a clean serial compile for comparisons. The driver omits
the emit measurement when the IR cache is enabled. It also omits the
check measurement if an exact module hit skips semantic analysis.

From the repository root, use the packaged self-hosted candidate or set
`NAXUS_VERIFY_SDK` to a development SDK. Run `mise run check-compiler-current`
for the compiler tests, import graphs, value layouts and record allocation checks without Rust.
The wider checks below also exercise the Rust reference compiler. They use
alpha.2 inputs for positive Rust loader comparisons and verify the expected
Rust rejection of the current source graph separately.

```sh
mise run check-bootstrap
mise run check-self-hosting-generated
cd compiler
bin=../.naxus/out/compiler/debug/compiler
"$bin" sources src/main.nx packages
"$bin" imports examples/main.nx packages
"$bin" check examples/main.nx packages
tmp=$(mktemp -d)
"$bin" compile examples/main.nx packages "$tmp/main.ll"
mise exec -- llvm-as "$tmp/main.ll" -o /dev/null
```

### Differential survey

From the repository root, run `mise run survey-compat -- /tmp/naxus-compat.json`.
Use a fresh report path. Add `--filter arrays/` for a subset or `--strict` to fail on every difference.
The task checks the local Rust compiler against the verified Debug and Release Stage 3
compilers from the SDK build. The report records the
checkout, binary hashes, per-feature counts and ordered diagnostics. It covers example entry
points, the compiler, bootstrap fixtures, selected standalone Rust spec inputs and boundary cases.
A compile match includes LLVM assembly verification. Only the explicit run list is linked
and executed in fresh directories. Runtime output and file contents are hex encoded.
Debug execution also uses ASan and checks tracked allocations.
The default survey fails on false accepts, tool or runtime failures, output differences
and selected regressions. Other over-rejections and diagnostic differences remain visible
in the report. A successful survey does not certify full compatibility.

Use `--filter numeric/overflow` to check the integer boundaries. The two negative cases
require the historical Rust result and the exact current diagnostic under ADR 0048.
An unconstrained literal must fit the signed default type. A magnitude above the
`u64` maximum is invalid even with an explicit type.
The report preserves the direct comparison in `rust_status` and records the current
expectation separately. Strict mode still fails on these differences. The explicit
`u64` case runs on all three compilers and compares both printed values.

The run list includes decimal and atomic operations, object transfer, references,
views, scoped allocation, layout, JSON collections, CQRS, async and reactive
pipelines, threads and a foreign library. The FFI test compiles the sample
C implementation separately. The driver does not infer arbitrary user libraries.

### Offline dependencies in the development SDK

Use `naxus add <name> <constraint> [--dev]` and `naxus remove <name> [--dev]`
to edit the manifest. The self-hosted CLI resolves packages under
`.naxus/packages/<name>/<version>/`. Run `naxus install --from <directory>`
to populate this store from a local mirror, or `naxus install` to use it
directly. Both retain existing pins. Preview the changes with `naxus outdated`
before using `naxus update` to reconsider all versions. Builds and editor requests
read `naxus.lock` without updating it. See the [workspace tests](scripts/bootstrap/test-workspace.py)
for examples of dependency declarations and lock restoration. These commands work offline.

### Compiler tests written in Naxus

From the repository root, run the same suite with the Rust seed and with
the Naxus development SDK. Use a complete SDK for the second command.

```sh
mise run build
mise run test-compiler
mise run test-compiler -- "$sdk/bin/naxus"
```

The task runs the [unit tests](src/) and [no-argument specifications](spec/),
then the [CLI specifications](contracts/) in a temporary copy.
Since `TestApp` starts each application without arguments, each CLI fixture
passes a fixed argument list to the real `Cli.run` with the entry interceptor.
The shell only stages files and launches suites. Assertions live in Naxus.
Use an isolated fixture for any command that may replace an output.

### Native application tests

On macOS arm64, build the compiler profiles and LLVM backend first. With
PostgreSQL tools on PATH and Homebrew libpq and OpenSSL 3 installed, run
the [application tests](scripts/bootstrap/test-applications.py) from the `compiler/` directory.

```sh
mise run check-bootstrap-applications
```

The test builds ten applications with each Naxus driver. It uses temporary
source and SDK copies, loopback ports and a new Unix-socket-only database.
It tests HTTP routing, interceptors, JSON, WebSocket text and binary frames,
SSE, PostgreSQL session reset, transactions, CQRS and JSON Lines export.
These entries remain compile-only in the portable survey.

The [service analysis](src/semantic/application/application.nx) resolves
providers, requests and query columns in Naxus. The [emitter](src/codegen/llvm/application-emitter.nx)
generates calls into [request-local runtime helpers](runtime/naxus_application.h).
The current subset expects literal ports, supported provider configurations
and known field layouts. General async, borrow checking, native library
discovery and arbitrary application graphs still have gaps.

### Development SDK

To exercise the self-hosted project
driver locally on macOS arm64, keep the evidence directories printed by
`mise run check-bootstrap-stages` from revision `64b4074` and the current
checkout. In a separate folder place the original .tar.gz archives from
[Alpha](https://github.com/naxus-lang/naxus/releases/tag/v0.1.0-alpha.1)
and [Preview](https://github.com/naxus-lang/naxus/releases/tag/v0.0.1-preview.1).
From the repository root use absolute paths and a new SDK destination.

```sh
mise run check-bootstrap-sdk -- "$previous" "$stages" "$archives" "$sdk"
# Compare with the extracted Alpha SDK on an identical, temporary project.
python3 -B -m scripts.compatibility.suite "$alpha/bin/naxus" "$sdk/bin/naxus"
mise run survey-compat -- "$report" --strict
mise exec -- python3 -B -m scripts.compatibility.compat "$comparison" --strict --stages "$stages" --compare-cases "$report"
"$sdk/bin/naxus" new demo
(cd demo && "$sdk/bin/naxus" test --all --jobs 2 --coverage && "$sdk/bin/naxus" run)
```

The test checks the previous compiler sources against `64b4074` and the
Release Stage 3 binary against its report. It uses that binary to build the
current compiler, which then recompiles itself with the current code generator. The
test compares its IR, object and executable against both Debug stages.
The offline installation test uses a temporary home and private mise directories.
The development SDK contains the Release Stage 3 executable, SDK runtime inputs,
precompiled core, host and task archives for -O0 and -O2, templates and a matching LSP server.
Stage 3 also builds the [one-shot editor](src/cli/editor/main.nx) from the same source
snapshot. It shares [request handling](src/cli/editor-cli.nx) with `naxus editor`.
The SDK records the editor digest in
`lib/naxus-editor-v2`. Installation checks both executables and compares editor responses.
Stage 3 also builds [naxus-daemon](src/cli/daemon/main.nx) from that snapshot.
The development SDK checks the digest in `lib/naxus-daemon-v1` during installation.
The LSP uses the one-shot editor by default. Set `NAXUS_DAEMON=fresh` for a
resident process or `NAXUS_DAEMON=reuse` to reuse syntax and [workspace bounds](src/driver/query-cache.nx).

The private macOS [stdio protocol](src/cli/daemon/frame.nx) uses
`NX1 id revision argc` followed by LF and NUL-terminated UTF-8 arguments.
IDs increase per process. The revision identifies the complete input snapshot.
The payload limit is 1 MiB and 4096 arguments. The response is compiler text
followed by NUL, `NX1 id revision status hits misses` and LF. EOF ends the session.
The default process accepts only `editor`. For trusted local callers,
`naxus-daemon --cli` also accepts project `check`, `compile` and `build`
in its working directory. Project commands read saved inputs independently of editor overlays.

With `--reuse`, a narrowed workspace inspection can reuse the last successful
set of inferred bounds in this generation (up to 4096 public members).
The selected files, overlay contents, resolved imports, routes and settings
must match. Each request rebinds the declarations and compares the current
`.nxi`, including after a build without a source change. Run
`python3 -B scripts/bootstrap/test-workspace-navigation.py "$sdk"` from
`compiler/` to compare one-shot editor positions with UTF-16 ranges in the LSP.

Run `python3 -B scripts/bootstrap/test-daemon.py "$sdk"` in the `compiler/` directory
with the sibling LSP checkout to verify recovery and generation eviction.
`python3 -B scripts/compatibility/sdk-gaps.py "$rust" "$sdk" report.json --strict`
checks additional migration cases and fails on status or failure-report differences.

Use this bundle only for local validation. The public packaging task is unchanged.

- [Project commands](src/cli/project-cli.nx) read a subset of `naxus.toml`, including
  the entry, aliases, output directory and profile-specific optimization.
- [Project builds](src/driver/project-build.nx) verify ownership before replacing
  executables or cleaning them. `--incremental` reuses IR after checking the source graph.
  `--parse-jobs` sends concrete imports to isolated copies of the same parser.
- Use `build --explain-cache`, `run --explain-cache` or
  `compile src/main.nx --incremental --explain-cache` to compare the current
  import graph with the previous IR cache entry. [DependencyImpact](src/driver/dependency-impact.nx)
  reports added and changed files, their transitive importers, the number of
  removed files and the IR hit or miss. Paths refer to resolved files. A
  changed resolution counts as a change to the importer.
- For one-shot `compile --incremental` with a main entry, the driver resolves
  imports and compares the entire input graph before semantic analysis.
  [IrCache](src/driver/ir-cache.nx) verifies ownership and the digest of the
  actual module bytes. On an exact hit, `semantic skipped IR hit` means the
  driver went directly to the usual runtime and output checks. With
  `--no-extern` or `--di-stack` it still validates the program. Native
  builds and runs need the checked instructions to select linker inputs.
- [DirectInputs](src/driver/direct-inputs.nx) records canonical paths and
  content hashes for simple named imports. On a subsequent incremental
  compile, `syntax skipped inputs verified` means [VerifiedFile](packages/@naxus/io/verified-file.nx) checked every
  file without rebuilding syntax trees. Directory imports, alternate paths,
  new symlinks or a failed check fall back to normal resolution.
- [NativeCache](src/driver/native-cache.nx) can skip LLVM object generation
  and linking for a matching executable in the default macOS Command Line
  Tools environment. It verifies the emitted module, compiler and profile,
  optimization level, SDK archive contents, toolchain identity and existing
  program. External link arguments, runtime C sources and unrecognized tool
  configurations require a new link. `--explain-cache` reports the executable
  hit separately from the IR hit. A cached `run` still starts the program.
- The one-shot driver saves file-local tokens and syntax trees in
  `.naxus/cache/self/syntax` after a successful check. The compiler encodes
  words through [Words](packages/@naxus/io/words.nx). [SyntaxImage](src/project/syntax-image.nx) matches the compiler,
  canonical path and text. A file with 131,072 or more tokens or nodes is
  parsed normally. The encoder caps the packed output at 64 MiB. Failed decodes
  retry with empty lists. `--explain-cache` reports the number of reused and
  parsed files. Import resolution runs on the current graph.
- [SemanticStore](src/driver/semantic-store.nx) keeps its own input graph and
  checked method bodies in `.naxus/cache/self/semantic`. A change invalidates
  the file and its transitive importers. The driver resolves signatures and
  injection again. [ScalarBodies](src/semantic/body/scalar-bodies.nx) can then
  restore a complete ordinary service class with explicit `int` and `boolean`
  parameters and results, supported arithmetic, comparisons, locals and
  injected calls. It remaps relative operands to the new instruction stream.
  Unsupported classes, rows over 1,024 instructions and failed restores
  use normal checking.
  `semantic receivers reused 2 stored 4` means two of four cacheable classes
  were restored. This class-level path always checks the entry. The IR
  cache still holds one complete LLVM module.
- `check`, `compile`, `build` and `run` in project mode accept `--workers N`
  (1 through 64, default 1). For example, `naxus compile src/main.nx --workers 4
  --timings -o app.ll` reports candidate methods, linear plans, the subset
  covering complete bodies (`body plans`), operand records (`operand steps`)
  and the worker limit when it exceeds one. [MethodPlanner](src/semantic/body/evaluation/method-planner.nx)
  considers ordinary methods with a final return. Unannotated integer locals
  can be checked together with that expression. Other prefixes use the
  ordered evaluator. Each candidate needs at least 16 nodes. A batch needs
  64 candidates and 16,384 nodes in total. One worker checks it inline.
  A fixed pool resolves references within each method and prepares relative
  arithmetic operands after local bindings. Repeated loads share a record.
  [Publication](src/semantic/README.md#worker-boundaries) validates the
  active slots and emits values and diagnostics in declaration order.
  For modules with at least 8,192 checked values and eight method ends,
  [MethodOutput](src/codegen/llvm/method-output.nx) also uses the limit for
  independent text buffers. This phase can run without any analysis jobs.
  `--timings` reports `IR methods` when TextBatch assembles those buffers.
  Split output and methods that supply a shared body stay on the serial path.
  Diagnostics and IR retain source order. The option is independent of
  `--parse-jobs` and the generated program's thread pools.
- [Split output](src/driver/split-build.nx) partitions method definitions into LLVM
  modules. A new inventory is published with the units in one directory exchange.
- [Test discovery](src/testing/suite-source.nx) uses the parser's method and
  decorator nodes. [The runner](src/testing/test-runner.nx) builds one virtual
  entry per selected case, executes it in a separate process and supports
  lifecycle hooks, async cases, skip, timeouts, console and HTTP specs.
- [Mock providers](src/testing/test-doubles.nx) replace the class in the test
  graph. An unmatched call fails the test. The checked examples cover scalar
  arguments and results. [Coverage](src/testing/instrumentation.nx) counts
  original statements, lines, methods and branches, including unused classes.
  Mock code contributes no hits to the original source. The summary goes to
  stderr. `.naxus/coverage/methods.txt` retains the per-case method trace.
- [SDK regression cases](scripts/bootstrap/test-suites.py) exercise successful
  and failing tests, including XML output and a child that exceeds its timeout.
- The bootstrap commands below remain available with explicit package and SDK paths.

### Driver arguments

The third argument selects the directory containing `@naxus`. Use a fresh output filename.
`sources` lists canonical paths once. `imports` groups references by target file.
Each nine-line record contains the source file, written path, name, start, end,
target file, resolved name, start and end. Offsets count Unicode scalars from zero,
excluding the end. A directory import uses the quoted path span and `*`.
The line protocol is internal and assumes paths without line breaks.

- [Loading](src/source/README.md) supports relative files, official packages and directory imports. The graph is local to one run. The current loader limits import depth to 128 and checks names across the reachable program.
- [Checking](src/semantic/README.md) supports double results, integer locals, branches, loops, enum matches with a single string or ByteChunk payload variant, double fields and inline byte arrays in records, and fixed int and u8 arrays. The compiler also supports integer shifts, bitwise operators, f32 arithmetic, nonempty int and u8 array literals, byte slice reads and fixed byte array results. The current array limit is 65,536 elements. Lists support integers, strings and records containing integers, enum tags and strings. Inserting or returning a record copies its strings.
- [Decimal](decimal.md) covers exact arithmetic, the checked math package, the Native storage experiment and ownership tests.
- Destructuring evaluates literal elements in source order. Array patterns require the same number of values. Object patterns select fields by name.
- Structs with one type parameter can store scalars and flat scalar records. Entry-class generic calls support a single type parameter, scalar and read-only `Slice<u8>` or `Slice<int>` arguments, and a scalar return expression with an optional early guard. Type arguments can be inferred or explicit. Nested generic calls inside a generic body are unsupported.
- `Kv.set`, `Kv.get` and `Kv.del` select the KV runtime during native linking. The compiler copies the borrowed result of `get` before another operation can invalidate it. A string result from `App.run()` is printed before cleanup.
- Methods on the entry class and injected services support exact overloads by argument count and type. The checker infers int, double, boolean and string results from a final return expression. Recursive calls require an explicit result type. Calls to helpers with inferred results need the checked signature before use. The compiler also supports nested constructor injection and transfer of freshly created local lists. An owned list can move between local bindings outside branches and loops. Calls borrow the receiver. The interceptor handles syntax errors and IoStatus failures.
- [LLVM](src/codegen/llvm/README.md) emits executable IR. The [native driver](src/native/README.md) selects the runtime sources, invokes the SDK LLVM backend and requests the final link. The reader fixture exercises native text open, read, status, close and release via the official I/O declarations.

Use `mise run structure -- load --package naxus-self` to locate files. The same filter works for `syntax`, `di`, `values`, `ownership`, `llvm` and `bootstrap`.

## Building the next generation

On macOS arm64 run `mise run check-bootstrap-stages` from the repository root.
The test [restores the compiler](scripts/bootstrap/seed.py) from alpha.2 through
`81f9c7f` and `64b4074`. It snapshots the source and SDK inputs in a new
temporary tree. After Stage 1, macOS sandbox-exec denies access to the checkout,
the seed, intermediate compiler and Rust tools. It also checks JSON list execution and HTTP linking. The printed evidence directory contains
`report.json`, the original products and the output of the common test applications.

For a single build use `naxus build <entry> <sdk-root> <new-directory> [--release]`
with the Naxus implementation. The root contains `packages/@naxus`, `runtime`
and `lib/libnaxus_llvm.dylib` from the same development SDK. The destination
must be new. It contains `main.ll`, `main.o` and `naxus` on success.
A failed build can leave intermediate files. Use a fresh destination on retry.
The target is arm64 macOS with SDK LLVM 20.1.8 and Apple clang.
The LSP server uses Rust and runs the SDK editor or daemon as a separate process.
