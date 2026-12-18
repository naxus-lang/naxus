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
| [generic-array](https://crates.io/crates/generic-array/0.14.7) | 0.14.7 | MIT |
| [libc](https://crates.io/crates/libc/0.2.191) | 0.2.191 | MIT OR Apache-2.0 |
| [postcard](https://crates.io/crates/postcard/1.2.0) | 1.2.0 | MIT OR Apache-2.0 |
| [proc-macro2](https://crates.io/crates/proc-macro2/1.0.107) | 1.0.107 | MIT OR Apache-2.0 |
| [quote](https://crates.io/crates/quote/1.0.47) | 1.0.47 | MIT OR Apache-2.0 |
| [serde](https://crates.io/crates/serde/1.0.230) | 1.0.230 | MIT OR Apache-2.0 |
| [serde_core](https://crates.io/crates/serde_core/1.0.230) | 1.0.230 | MIT OR Apache-2.0 |
| [serde_derive](https://crates.io/crates/serde_derive/1.0.230) | 1.0.230 | MIT OR Apache-2.0 |
| [sha2](https://crates.io/crates/sha2/0.10.9) | 0.10.9 | MIT OR Apache-2.0 |
| [syn](https://crates.io/crates/syn/3.0.10) | 3.0.10 | MIT OR Apache-2.0 |
| [thiserror](https://crates.io/crates/thiserror/2.0.21) | 2.0.21 | MIT OR Apache-2.0 |
| [thiserror-impl](https://crates.io/crates/thiserror-impl/2.0.21) | 2.0.21 | MIT OR Apache-2.0 |
| [typenum](https://crates.io/crates/typenum/1.20.1) | 1.20.1 | MIT OR Apache-2.0 |
| [unicode-ident](https://crates.io/crates/unicode-ident/1.0.27) | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 |
| [version_check](https://crates.io/crates/version_check/0.9.5) | 0.9.5 | MIT/Apache-2.0 |

## Building and redistributing

- The Rust compiler emits textual LLVM IR. The LLVM Kaleidoscope tutorial
  informed the original design. LLVM tools run separately. See the
  [LLVM license](https://llvm.org/LICENSE.txt).
- WebSocket uses OpenSSL libcrypto. TLS also uses libssl.
  See the [OpenSSL license](https://openssl-library.org/source/license/).
- PostgreSQL examples require libpq. See the
  [PostgreSQL license](https://www.postgresql.org/about/licence/).
- Benchmark implementations may download separate tools and packages
  when explicitly run. They are not required for the quick start.

For binary distributions, inventory the actual linked and bundled versions
and include their applicable licenses and notices, including Unicode data
notices where required. This source inventory alone is not a binary notice bundle.

## Optional benchmarks

The [async Rust comparison](benchmarks/async-src/Cargo.lock.in) additionally
fetches tokio 1.54.1 (MIT) and pin-project-lite 0.2.19 (Apache-2.0 OR MIT).
The [ORM comparison manifest](benchmarks/orm-src/package.json) lists the
direct Node packages. No node_modules tree is included. Resolve and review
the complete dependency graph before redistributing benchmark binaries.
