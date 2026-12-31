# Naxus Alpha

[日本語・開発リファレンス](README.ja.md) · [License](LICENSE) · [Third-party components](THIRD_PARTY.md)

Naxus compiles TypeScript-like source to native executables through LLVM IR.
In [this example](compiler/examples/main.nx), the compiler resolves the constructor
dependency on [GreetingService](compiler/examples/greeting-service.nx) at build time.

```ts
import { GreetingService } from './greeting-service.nx';

class App {
  constructor(private greeting: GreetingService) {}

  run() {
    return this.greeting.text();
  }
}
```

## Self-hosted development workspace

The [workspace](naxus.workspace.toml) builds the [CLI](cli), [compiler](compiler), [development server](tools/dev), [debugger](tools/debug) and [package manager](tools/pm) separately. The [language server](tools/lsp) still uses Cargo. On macOS arm64, start with a full Git checkout. Follow the [local SDK setup](#building-and-testing-a-local-sdk-contributors) and run `mise run package-mise`. The [bootstrap](compiler/scripts/bootstrap/seed.py) verifies the published alpha.2 archive and rebuilds the workspace-capable compiler at `81f9c7f`. It then builds `64b4074` to recognize the standard file, stream and process APIs. The current tree is compiled unchanged. To repeat development builds, set `SEED="$(cat compiler/out/self-hosted/stages)/candidate"` and choose a new absolute path for `DEST`.

```sh
cargo build --locked --release --manifest-path tools/lsp/Cargo.toml
python3 -B compiler/scripts/bootstrap/build-workspace.py "$SEED" "$DEST"
"$DEST/bin/naxus" --dry --package ...compiler check
"$DEST/bin/naxus" check
"$DEST/bin/naxus" test --all --jobs 3
"$DEST/bin/naxus" --package cli build --release
"$DEST/bin/naxus" --package pm build --release
python3 -B compiler/scripts/bootstrap/test-workspace.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-public-modules.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-native-values.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-native-requirements.py "$DEST"
# @naxus/crypto uses Homebrew openssl@3 on macOS. Add --listen to test the loopback API.
bash compiler/scripts/bootstrap/test-auth-crypto.sh "$DEST"
python3 -B compiler/scripts/bootstrap/test-web-screens.py "$DEST"
# Create a disposable compiler for the historical paired Native/JS fixtures.
PROBES="$(mktemp -d)/sdk"
python3 -B compiler/scripts/bootstrap/build-comparison.py "$DEST" "$PROBES"
python3 -B compiler/scripts/bootstrap/test-resolved-dependencies.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-js-plan.py "$PROBES"
python3 -B compiler/scripts/architecture/test-package-resolution.py
python3 -B compiler/scripts/bootstrap/test-registry.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-package-definitions.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-driver.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-analysis-structure.py
python3 -B compiler/scripts/bootstrap/test-analysis.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-generation.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-desktop-structure.py
python3 -B compiler/scripts/bootstrap/test-desktop-native.py "$DEST"  # macOS workspace SDK
python3 -B compiler/scripts/bootstrap/test-private-libraries.py "$DEST"  # local registry and relocated libraries
python3 -B compiler/scripts/bootstrap/test-tailwind.py "$DEST" --reject-only  # no download
# To test CSS generation, pass the official Tailwind CLI v4.3.5 for macOS arm64.
# python3 -B compiler/scripts/bootstrap/test-tailwind.py "$DEST" /path/to/tailwindcss-macos-arm64
python3 -B compiler/scripts/bootstrap/test-js.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-templates.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-browser.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-static-web.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-routing.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-platform.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-hydration.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-site.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-hmr.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-dev.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-debug.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-component-debug.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-component-instances.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-state-debug.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-browser-debug.py "$PROBES"
python3 -B compiler/scripts/bootstrap/test-stages.py --seed-sdk "$SEED"
```


Run `naxus debug` in the [Web screens example](compiler/examples/web-screens/).
Click one of the two counters, then follow the About link. Both hosts use the
same checked route table and keep separate component state. Change a text
literal to try hot updates. Use `naxus debug --headless` or
[`naxus debug --stdio`](tools/debug/README.md#browser-commands) for the debugger.

The Native entry registers the root component and optional routes with
`@WebApplication`. The same `naxus build` publishes the executable and
`main.mjs` for registered screens. Debug also produces `main.mjs.map`.
The [static Web example](compiler/examples/static-web/) serves HTML and CSS
from `public/` with a Native executable alone. Run `naxus build --release`
there and launch `./out/release/static-web`.

For registered screens, start the assembled `./out/release/.naxus-web/native --port 8081`.
Add `--api-port 19273` to forward `/api` and its descendants to a separate
Native API on IPv4 loopback. See the [four-package example](https://github.com/naxus-lang/naxus-realworld-example-app/blob/main/README.md#web-と-api-の分離起動).

Web rejects external API redirects by default. To pass through an authorization redirect, set both `NAXUS_WEB_AUTH_PATH=/api/login` and `NAXUS_WEB_AUTH_ENDPOINT=https://identity.example.invalid/authorize` on the Web process. Only a GET on that exact path may return a 302 to the configured HTTPS endpoint with a query. Web never follows it.

The [comparison driver](compiler/scripts/bootstrap/build-comparison.py)
links a private manifest policy into a disposable copy. Historical examples
with `target`, including [the calculation fixture](compiler/examples/js-calculation/),
exercise the generators through that copy. The SDK rejects application
`target` and has no standalone JavaScript build command.

At the root, `check`, `build` and `test` run applicable tasks in dependency order. Inside a package, they target that package. Use `--package pm...` to include its dependencies or `--package ...compiler` to include consumers of the compiler. Repeat `--package` to combine selections. Put `--dry` before the command to preview the order.

For the legacy command examples using `target/`, `scripts/` and `examples/`, use `compiler/` as the working directory.

## Install the SDK with mise

On an Apple Silicon Mac, follow [Get started](https://naxus-lang.org/docs/start).
The [GitHub prerelease notes](https://github.com/naxus-lang/naxus/releases)
include SHA-256 digests for the release files.
Use [mise](https://mise.jdx.dev/) with shell activation and Xcode Command
Line Tools. The SDK includes the CLI, language server, LLVM backend, runtime and official packages. Users do
not need Rust, Cargo, Python or a separate LLVM installation.

```sh
mise use -g github:naxus-lang/naxus@0.1.0-alpha.2
naxus doctor
```

### Building and testing a local SDK (contributors)

The language server is included in [tools/lsp](tools/lsp). Follow the contributor setup below,
install the Rust library notices with `rustup component add rust-docs --toolchain 1.88.0`
if missing, then run `mise run package-mise`. For an isolated install test
with no global configuration changes, use `mise run check-m25`.
For the VSIX and release checks, use Node.js 24 and run
`npm --prefix tools/lsp/editors/vscode ci --ignore-scripts --no-audit --no-fund`
in this directory first. Then run `mise run check-release` to verify the SDK,
build the VSIX and preview the release notes. The [tag workflow](.github/workflows/release.yml)
creates a draft only. The checks inspect the available Git history for author
and committer email addresses, scan the SDK, VSIX and release notes for local
paths and personal email addresses, and verify ad hoc signatures on the
macOS binaries. These builds have no Developer ID signature or Apple notarization.

To install globally from a trusted local archive, start in the directory
containing the archive and its SHA-256 file (`compiler/out/dist` for a local build).
This writes the user's global mise configuration. Keep both files for future installs.

```sh
version=0.1.0-alpha.2
archive="$PWD/naxus-$version-macos-arm64.tar.gz"
digest=$(cut -d' ' -f1 "$archive.sha256")
mise use -g "http:naxus[url=file:///${archive#/},bin_path=bin,checksum=sha256:$digest]@$version"
```

In a separate working directory outside this checkout, try the following.
Both runs should print `Hello, Naxus!`.

```sh
naxus --version
naxus doctor
naxus new hello
cd hello
naxus check
naxus test --all
naxus run
naxus build --release
./out/release/hello
```

Commands use the nearest ancestor `naxus.toml` including the current directory.
Remove the former `[project]` header. Set `name` and `version` at the top level.
The CLI detects `src/main.nx` or `main.nx`. If both exist, set `entry = "src/main.nx"`
before the first table. File commands still work without a manifest.

```toml
name = "hello"
version = "0.1.0"

[paths]
"@app" = "./src"

[build]
output = "out"

[build.debug]
optimization = 0

[build.release]
optimization = 2
```

Only the first two lines are required. The sample shows the default build settings.
Each mode overrides individual keys in `[build]`. Optimization accepts 0 through 3.
Tests use the same debug and release settings. There is no `[build.test]`.
`@app/order` resolves to `src/order.nx` relative to the manifest. The SDK reserves
`@naxus`. Use `[dependencies]` and `[dev-dependencies]` only for external version
declarations. The compiler diagnoses imports of these packages because fetching
is pending. Application imports of development dependencies are rejected even in debug.

- On Apple Silicon, `build` and `run` load the SDK's LLVM 20.1.8 backend to
  verify and optimize incremental IR and emit an arm64 object. Apple clang
  compiles C and assembly and drives the final link. `CC` controls this last
  step. The resulting executable does not require the LLVM library.
  `naxus doctor` checks the backend version. A missing or mismatched library
  stops the build. Reinstall the SDK or run `mise run build` in a source checkout.
  Debug uses `-O0` (plus `-g` for C) under `out/debug`. Release uses `-O2` under `out/release`.
- `run --release -- arg` forwards arguments and the program's exit status.
  `--link demo.c` adds a C source, object or static library (repeatable).
- `naxus clean` removes verified binaries for the current project and its
  current IR cache. It preserves unrelated files and rejects modified binaries.
- WebSocket needs OpenSSL 3. PostgreSQL needs libpq and `pg_config`.
  Neither is needed for the generated example.

## VS Code and Cursor

Run `mise which naxus-lsp` and `naxus-lsp --version` in the project folder.
The server ships with the CLI and uses the same SDK version. In the editor's
Extensions view, select **Install from VSIX…** and choose `naxus-0.1.0.vsix`
from the same release (locally, `compiler/out/dist` after `mise run check-release`).
Open the trusted project folder and a `.nx` file.

The extension uses the SDK selected by mise and falls back to PATH if the
CLI cannot be found. The absolute setting `naxus.languageServerPath`
overrides discovery. For troubleshooting see **Output → Naxus** and
**Naxus: Restart Language Server**. See the [editor guide](tools/lsp)
for completion, hover, signature help and Go to Definition. The development SDK uses its bundled Naxus editor for queries and diagnostics, including unsaved changes to dependencies. In restricted mode the server stays off.

## Testing an application

`naxus new` creates [a unit test](compiler/rust-compiler/src/templates/greeting-service.test.nx) and
[a CLI spec](compiler/rust-compiler/src/templates/greeting.spec.nx). Run the following in the project.

```sh
naxus test                    # src/**/*.test.nx
naxus spec                    # spec/**/*.spec.nx
naxus test --all --release
naxus test --coverage
naxus test --list
naxus test --jobs 2 greeting
naxus test --all --junit > results.xml
```

Each file contains a named class. Use `@Test()` for unit cases and `@Spec()`
for application behavior. Cases run in fresh processes. Coverage counts only
unit tests against application methods in `src`, including untested files.
The table on stderr shows lines, methods, statements, branches (`if` outcomes
and `match` arms), and uncovered line ranges. Statements on one line count
separately. A line counts as covered if any statement starting on it ran.
Set `NO_COLOR=1` to turn off terminal colors.
Specs start the application for each case with `NAXUS_ENV=spec`. Configure
an isolated database before running a DB-backed spec. There is no automatic
database setup. See the [test guide](README.ja.md#テスト基盤) for mocks, HTTP
and reporting details.

## Official packages

The SDK bundles official packages under `packages/@naxus/`. Import named types
directly from a package or use a file path such as `@naxus/http/http-options`.
Named package imports load only the selected files and their dependencies.

```nx
import { Controller, Get, HttpOptions } from '@naxus/http';
import { Scoped } from '@naxus/di';
```

This is a breaking change. Replace `stdlib/http/get` with `@naxus/http/get`,
`packages/naxus-http/http-options` with `@naxus/http/http-options`, and
`packages/naxus-db-orm/schema` with `@naxus/orm/schema`. Relative imports are unchanged.

## Build from source on Apple Silicon

Install Xcode Command Line Tools with `xcode-select --install` if needed.
With [Homebrew](https://brew.sh/), run `brew install mise python openssl@3 zstd`.
Review [mise.toml](mise.toml) before trusting it. The first build downloads
Rust 1.88.0, LLVM 20.1.8 and Cargo dependencies.

```sh
git clone https://github.com/naxus-lang/naxus.git
cd naxus
mise trust
mise install
mise run doctor
mise run build
mise run aot
```

Look for `naxus` followed by `aot exit code: 0`.

## Start an HTTP project with the SDK

Run in an empty working directory. The generated service binds to
127.0.0.1 and includes a unit test and a live HTTP spec.

```sh
naxus new my-api --template http
cd my-api
naxus test --all
naxus run
```

In a second terminal use `curl -fsS http://127.0.0.1:8080/api/health`.
Expect HTTP 200 and `ok`. Press Ctrl+C to stop the server.

## Run the HTTP API from source

The [web example](compiler/examples/web/main.nx) includes WebSocket support and links
OpenSSL libcrypto. Neither example needs a database or another Naxus checkout.

```sh
python3 -B scripts/build-web.py examples/web/main.nx -o out/web/app
out/web/app
```

From a second terminal, run `curl -fsS http://127.0.0.1:19084/api/health`.
Expect `ok`. Stop the server with Ctrl+C in the first terminal.

## Alpha limitations

- Syntax and APIs may change. Only Apple Silicon macOS is targeted for
  source installation. Production deployment has not been validated.
- Reassigning a nullable local is unsupported. Bind a new local instead.
- Opening 256 simultaneous connections on macOS can cause connection resets.
- External package downloads and in-editor test execution are unavailable.

[Report bugs](https://github.com/naxus-lang/naxus-docs/issues) with the
revision, platform, smallest reproducer, expected result and actual output.
Remove sensitive information before posting.

## Development

[Rust compiler and SDK](compiler/rust-compiler/README.md) · [Self-hosted compiler](compiler/README.md) · [Shared LLVM backend](compiler/backend/llvm/README.md)

Start with [CLI commands](compiler/rust-compiler/src/cli/commands), [compilation and caching](compiler/rust-compiler/src/driver),
[shared analysis](compiler/rust-compiler/crates/naxus-syntax/README.md) or [LLVM IR generation](compiler/rust-compiler/crates/naxus-codegen-llvm/src).
The language server depends on the shared analysis crate. Only the compiler needs the LLVM backend.
Rust integration tests live under each package's `tests/` and are registered in `Cargo.toml`.
The [Naxus compiler project](compiler) uses `src/**/*.test.nx` and `spec/**/*.spec.nx`.

Run `mise run structure` to see workspace dependencies and feature names.
Use `mise run structure -- async_flow` to find the lowering and LLVM entry points,
their tests and ADRs. Use `mise run structure -- --package naxus-syntax --json`
for directories, unit test files and registered specs.
Combine filters with `mise run structure -- numeric --package naxus-syntax --tests`.
Use `--implementation` or `--adr` for other link types. See [the guide format](compiler/scripts/architecture/README.md).

For current compiler work, run `mise run check-compiler-current` with the packaged
candidate or set `NAXUS_VERIFY_SDK` to a self-hosted development SDK. This runs
unit and spec tests, loader checks, array and numeric cases and allocation failure tests without the Rust compiler.
Build the local SDK before running `mise run check-examples`.

[Developer Preview](.github/workflows/preview.yml) runs package resolution and
compiler structure regressions on Linux for pushes to work branches and for
pull requests. The push checks the branch head. The pull request checks the
proposed merge. Both check preview links, compare the dependency list with
`Cargo.lock` and scan source files for sensitive data. To run these checks locally,
use `python3 -B compiler/scripts/check-preview.py` from the repository root.
Run the relevant tests for your changes before opening a pull request.

Automatic Developer Preview runs on pushes to `main` are temporarily paused.
Manual runs still use the full macOS
[SDK verification pipeline](.github/actions/verify-sdk/action.yml).
The [regression runner](.github/actions/verify-sdk/regression.py) starts
source checks and the legacy Release parser test during the build.
The paused main-push workflow builds stage 1 and then Release stage 2 before starting
any Debug compiler builds. Once Release stage 2 is ready the builder
assembles the SDK candidate and collects the Rust and stage 1 results
for the compatibility survey in parallel. JS fixtures use the packaged SDK.

Five macOS jobs receive the same candidate, identified by artifact ID and
verified against its SHA-256 before extraction. One job checks the bootstrap
inputs and toolchain, builds Release stage 3 and both Debug stages and
compares each pair of generations byte for byte. It verifies that the
packaged compiler matches Release stage 3, then checks the survey inputs,
reference results and case list before comparing both stage 3 compilers.
It also runs the legacy Debug parser test, `doctor` and `check`, isolated
installs, the release dry run and the source preview. The other four jobs cover the comparison SDK, generation,
runtime and web. Each runs up to three checks at a time, for twelve in
parallel across these four jobs. They start without waiting for the
bootstrap comparisons or the basic SDK checks.
A failure in any job fails the workflow without cancelling its siblings.
The two artifacts expire after one day. Manual and release runs use the
same checks on one Mac with up to ten concurrent checks, five of them
compilation-heavy.

The Release parser tests run unit, compiler spec and sample project checks
separately. The generation probe builds the compiler, editor and daemon
independently before checking their traces. Checks needing the comparison
SDK wait for its build. Each check has its own temporary directory and log.
Failures and blocked checks fail the run even when other checks succeed.

The SDK build runs the Rust tools alongside the self-hosted compiler.
Manual and release runs complete both bootstrap comparisons before
assembling the package with the Release stage 3 compiler.

The paused main-push workflow can reuse the LLVM backend and pinned Naxus predecessors
when the toolchain fingerprint and file digests match. It still builds the
Rust reference compiler and checks both generations, the SDK and the LSP.
Manual runs and releases build from scratch and also run the
[standalone Rust tests](.github/actions/verify-sdk/standalone-rust.sh).
Run the Rust suite locally with `mise exec -- cargo test --manifest-path compiler/Cargo.toml --workspace --locked`.
Use `mise run check-architecture` to check dependencies and test discovery,
`mise run check-build-id` to test cache invalidation after an LLVM change, and
`mise run check-parser-project` to run both parser test profiles.
The [self-hosting check](compiler/examples/compiler-mini/self/README.md) runs the Naxus parser on
its own source files and compares tokens, AST structure and diagnostic positions against Rust.
Run `mise run check-self-hosting` for the current project or `mise run check-self-hosting-generated`
for the fixed Alpha files and 1,000 additional cases. Both cover reachable dependencies
of the parser and the [Naxus compiler](compiler/README.md). Use `mise run check-bootstrap`
to compare import graphs, diagnostics and native results from the generated LLVM IR.
On macOS arm64, `mise run check-bootstrap-stages` builds the next two generations
with the SDK backend and compares their IR, objects and executables in both profiles.
Run `mise run check-frontend` to compare diagnostics and IR for incomplete, deeply nested, cyclic and generated inputs across loading modes.
For a byte comparison with an extracted Alpha SDK, run `mise run compare-alpha -- /path/to/bin/naxus`.

Give each `compile --emit-units` input its own output directory. The compiler records
generated units in `.naxus-units`. Reusing the directory with fewer units removes
obsolete files whose contents still match. Choose an empty directory if you have
edited units or have outputs from a version without an inventory.

Run performance measurements in [naxus-benchmarks](https://github.com/naxus-lang/naxus-benchmarks) alongside this checkout. Compiler builds and tests work without it.
For revision comparisons, use commits available in your checkout.

Naxus is developed with AI assistance. Its creator directs language design,
architecture and development priorities.

The compiler uses Apache-2.0. Runtime, standard library, packages and examples
use MIT. See [licensing and redistribution](LICENSE).
