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

## Build on Apple Silicon

Install Xcode Command Line Tools with `xcode-select --install` if needed.
With [Homebrew](https://brew.sh/), run `brew install mise python openssl@3`.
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
- Standalone CLI installation, package resolution and editor distribution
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
