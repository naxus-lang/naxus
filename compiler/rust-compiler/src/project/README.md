# project

## project

Discover the manifest, select the output profile and verify file ownership before build, publish and clean.

- Implementation · [Discovery and profiles](mod.rs), [Output ownership](output.rs), [Build and clean](../driver/build.rs), [Manifest](../../crates/naxus-syntax/src/manifest.rs)
- Tests · [Project CLI](../../tests/project.spec.rs), [Installed SDK](../../../../.github/scripts/release/test-m25.py)
- [ADR 0077](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0077-mise-project-cli.md), [ADR 0080](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0080-hierarchical-manifest.md)
