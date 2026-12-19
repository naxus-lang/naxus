# Naxus Developer Preview

[日本語・開発リファレンス](README.ja.md) · [License](LICENSE) · [Third-party components](THIRD_PARTY.md)

Naxus compiles TypeScript-like source to native executables through LLVM IR.
In [this example](examples/main.nx), the compiler resolves the constructor
dependency on [GreetingService](examples/greeting-service.nx) at build time.

```ts
import { GreetingService } from './greeting-service.nx';

class App {
  constructor(private greeting: GreetingService) {}

  run() {
    return this.greeting.text();
  }
}
```

## Install the CLI with mise (M25.2)

The official installation path is mise on Apple Silicon macOS. This preview
is a local distribution test. GitHub Releases assets have not been published.
Use [mise](https://mise.jdx.dev/) with shell activation and Xcode Command
Line Tools. The packaged SDK includes the runtime and libraries. Users do
not need Rust, Cargo, Python or a separate LLVM installation.

To produce the archive from source, follow the contributor setup below,
install the Rust library notices with `rustup component add rust-docs --toolchain 1.88.0`
if missing, then run `mise run package-mise`. For an isolated install test
with no global configuration changes, use `mise run check-m25`.
Maintainers can run `mise run check-release` to include offline release checks
and preview the notes. The [tag workflow](.github/workflows/release.yml)
creates a draft only. The first binary preview is planned after M25.4.

To install globally from a trusted local archive, start in the directory
containing the archive and its SHA-256 file (`out/dist` for a local build).
This writes the user's global mise configuration. Keep both files for future installs.

```sh
version=0.1.0-preview.1
archive="$PWD/naxus-$version-macos-arm64.tar.gz"
digest=$(cut -d' ' -f1 "$archive.sha256")
mise use -g "http:naxus[url=file://$archive,bin_path=bin,checksum=sha256:$digest]@$version"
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
declarations. The preview diagnoses imports of these packages because fetching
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

## Testing an application

`naxus new` creates [a unit test](src/templates/greeting-service.test.nx) and
[a CLI spec](src/templates/greeting.spec.nx). Run the following in the project.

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
git clone https://github.com/naxus-lang/naxus-compiler.git
cd naxus-compiler
mise trust
mise install
mise run doctor
mise run build
mise run aot
```

Look for `naxus` followed by `aot exit code: 0`.

## Run the HTTP API

The [web example](examples/web/main.nx) includes WebSocket support and links
OpenSSL libcrypto. Neither example needs a database or another Naxus checkout.

```sh
python3 -B scripts/build-web.py examples/web/main.nx -o out/web/app
out/web/app
```

From a second terminal, run `curl -fsS http://127.0.0.1:19084/api/health`.
Expect `ok`. Stop the server with Ctrl+C in the first terminal.

## Preview limitations

- Syntax and APIs may change. Only Apple Silicon macOS is targeted for
  source installation. Production deployment has not been validated.
- Reassigning a nullable local is unsupported. Bind a new local instead.
- Opening 256 simultaneous connections on macOS can cause connection resets.
- Local dependency resolution and editor distribution
  are planned for later milestones.

[Report bugs](https://github.com/naxus-lang/naxus-compiler/issues) with the
revision, platform, smallest reproducer, expected result and actual output.
Remove sensitive information before posting.

## Development

Run `mise exec -- cargo test --workspace --locked` and `mise run check-examples`.
See [benchmarks](benchmarks/README.md) for performance measurements.
For revision comparisons, use commits available in your checkout.

Naxus is developed with AI assistance. Its creator directs language design,
architecture and development priorities.

The compiler uses Apache-2.0. Runtime, standard library, packages and examples
use MIT. See [licensing and redistribution](LICENSE).
