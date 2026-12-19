# Third-party components

This source preview does not bundle Rust crates, LLVM, Apple tools,
OpenSSL, PostgreSQL or other language toolchains. Cargo fetches the
following packages according to Cargo.lock. The license expressions come
from their package manifests.

| Package | Version | License |
| --- | --- | --- |
| [block-buffer](https://crates.io/crates/block-buffer/0.10.4) | 0.10.4 | MIT OR Apache-2.0 |
| [cfg-if](https://crates.io/crates/cfg-if/1.0.5) | 1.0.5 | MIT OR Apache-2.0 |
| [cobs](https://crates.io/crates/cobs/0.3.0) | 0.3.0 | MIT OR Apache-2.0 |
| [cpufeatures](https://crates.io/crates/cpufeatures/0.2.17) | 0.2.17 | MIT OR Apache-2.0 |
| [crypto-common](https://crates.io/crates/crypto-common/0.1.7) | 0.1.7 | MIT OR Apache-2.0 |
| [digest](https://crates.io/crates/digest/0.10.7) | 0.10.7 | MIT OR Apache-2.0 |
| [embedded-io](https://crates.io/crates/embedded-io/0.4.0) | 0.4.0 | MIT OR Apache-2.0 |
| [embedded-io](https://crates.io/crates/embedded-io/0.6.1) | 0.6.1 | MIT OR Apache-2.0 |
| [equivalent](https://crates.io/crates/equivalent/1.0.3) | 1.0.3 | Apache-2.0 OR MIT |
| [generic-array](https://crates.io/crates/generic-array/0.14.7) | 0.14.7 | MIT |
| [hashbrown](https://crates.io/crates/hashbrown/0.17.2) | 0.17.2 | MIT OR Apache-2.0 |
| [indexmap](https://crates.io/crates/indexmap/2.15.0) | 2.15.0 | Apache-2.0 OR MIT |
| [libc](https://crates.io/crates/libc/0.2.191) | 0.2.191 | MIT OR Apache-2.0 |
| [postcard](https://crates.io/crates/postcard/1.2.0) | 1.2.0 | MIT OR Apache-2.0 |
| [proc-macro2](https://crates.io/crates/proc-macro2/1.0.107) | 1.0.107 | MIT OR Apache-2.0 |
| [quote](https://crates.io/crates/quote/1.0.47) | 1.0.47 | MIT OR Apache-2.0 |
| [serde](https://crates.io/crates/serde/1.0.230) | 1.0.230 | MIT OR Apache-2.0 |
| [serde_core](https://crates.io/crates/serde_core/1.0.230) | 1.0.230 | MIT OR Apache-2.0 |
| [serde_derive](https://crates.io/crates/serde_derive/1.0.230) | 1.0.230 | MIT OR Apache-2.0 |
| [serde_spanned](https://crates.io/crates/serde_spanned/1.1.3) | 1.1.3 | MIT OR Apache-2.0 |
| [sha2](https://crates.io/crates/sha2/0.10.9) | 0.10.9 | MIT OR Apache-2.0 |
| [syn](https://crates.io/crates/syn/3.0.10) | 3.0.10 | MIT OR Apache-2.0 |
| [thiserror](https://crates.io/crates/thiserror/2.0.21) | 2.0.21 | MIT OR Apache-2.0 |
| [thiserror-impl](https://crates.io/crates/thiserror-impl/2.0.21) | 2.0.21 | MIT OR Apache-2.0 |
| [toml](https://crates.io/crates/toml/0.9.12+spec-1.1.0) | 0.9.12+spec-1.1.0 | MIT OR Apache-2.0 |
| [toml_datetime](https://crates.io/crates/toml_datetime/0.7.5+spec-1.1.0) | 0.7.5+spec-1.1.0 | MIT OR Apache-2.0 |
| [toml_parser](https://crates.io/crates/toml_parser/1.1.7+spec-1.1.0) | 1.1.7+spec-1.1.0 | MIT OR Apache-2.0 |
| [toml_writer](https://crates.io/crates/toml_writer/1.2.0+spec-1.1.0) | 1.2.0+spec-1.1.0 | MIT OR Apache-2.0 |
| [typenum](https://crates.io/crates/typenum/1.20.1) | 1.20.1 | MIT OR Apache-2.0 |
| [unicode-ident](https://crates.io/crates/unicode-ident/1.0.27) | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 |
| [version_check](https://crates.io/crates/version_check/0.9.5) | 0.9.5 | MIT/Apache-2.0 |
| [winnow](https://crates.io/crates/winnow/0.7.15) | 0.7.15 | MIT |
| [winnow](https://crates.io/crates/winnow/1.0.5) | 1.0.5 | MIT |

## Building and redistributing

- The macOS arm64 SDK bundles a private backend built from LLVM 20.1.8
  (Apache-2.0 WITH LLVM-exception, see [LLVM notices](backend/LICENSE-LLVM.txt)).
  The backend links the Homebrew zstd static library (BSD-3-Clause).
  The binary archive includes both notices under `licenses/`, with the
  zstd notice from the installation used to build the backend.
- WebSocket uses OpenSSL libcrypto. TLS also uses libssl.
  See the [OpenSSL license](https://openssl-library.org/source/license/).
- PostgreSQL examples require libpq. See the
  [PostgreSQL license](https://www.postgresql.org/about/licence/).
- Benchmark implementations may download separate tools and packages
  when explicitly run. They are not required for the quick start.

For binary distributions, inventory the actual linked and bundled versions
and include their applicable licenses and notices, including Unicode data
notices where required. This source inventory alone is not a binary notice bundle.

## Editor distribution

The SDK also ships naxus-lsp. Its dependencies are locked separately in
[naxus-lsp](https://github.com/naxus-lang/naxus-lsp) at the revision in
[verify-sdk](.github/actions/verify-sdk/action.yml). SDK packaging collects
license files from both Cargo graphs in `licenses/`. The standalone VSIX
includes `LICENSE.txt` and the bundled JavaScript notices in `out/THIRD_PARTY.txt`.

## Optional benchmarks

The [async Rust comparison](benchmarks/async-src/Cargo.lock.in) additionally
fetches tokio 1.54.1 (MIT) and pin-project-lite 0.2.19 (Apache-2.0 OR MIT).
The [ORM comparison manifest](benchmarks/orm-src/package.json) lists the
direct Node packages. No node_modules tree is included. Resolve and review
the complete dependency graph before redistributing benchmark binaries.
