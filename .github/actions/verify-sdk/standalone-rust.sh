#!/bin/bash
set -euo pipefail
mise exec -- cargo test --manifest-path compiler/Cargo.toml --workspace --locked
mise run check-frontend
mise run check-build-id
