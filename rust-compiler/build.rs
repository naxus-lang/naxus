// A package version alone does not identify local compiler builds.
use sha2::{Digest, Sha256};
use std::{env, fs, path::Path, process::Command};

fn hash_tree(path: &Path, hash: &mut Sha256) {
    if path.is_dir() {
        let mut paths: Vec<_> = fs::read_dir(path)
            .unwrap()
            .map(|e| e.unwrap().path())
            .collect();
        paths.sort();
        for child in paths {
            // Navigation guides change independently of the compiler.
            if child.file_name().is_none_or(|name| name != "README.md") {
                hash_tree(&child, hash);
            }
        }
    } else {
        hash.update(path.as_os_str().as_encoded_bytes());
        hash.update([0]);
        hash.update(Sha256::digest(fs::read(path).unwrap()));
    }
}

fn main() {
    let mut hash = Sha256::new();
    for path in [
        "src",
        "../backend/llvm/VERSION",
        "../backend/llvm/src/llvm.c",
        "../backend/llvm/include/naxus_llvm.h",
        "../packages/@naxus/http/http-router.nx",
        "crates/naxus-syntax/src",
        "crates/naxus-codegen-llvm/Cargo.toml",
        "crates/naxus-codegen-llvm/src",
        "Cargo.toml",
        "../Cargo.toml",
        "../Cargo.lock",
        "crates/naxus-syntax/Cargo.toml",
        "build.rs",
    ] {
        println!("cargo:rerun-if-changed={path}");
        hash_tree(Path::new(path), &mut hash);
    }
    for key in [
        "TARGET",
        "PROFILE",
        "OPT_LEVEL",
        "DEBUG",
        "CARGO_ENCODED_RUSTFLAGS",
    ] {
        hash.update(env::var(key).unwrap_or_default());
        hash.update([0]);
    }
    hash.update(
        Command::new(env::var_os("RUSTC").unwrap())
            .arg("-vV")
            .output()
            .unwrap()
            .stdout,
    );
    println!("cargo:rustc-env=NAXUS_BUILD_ID={:x}", hash.finalize());
}
