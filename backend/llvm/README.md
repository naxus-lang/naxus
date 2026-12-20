# Private LLVM backend

[The C implementation](src/llvm.c) uses the LLVM C API. Both compilers supply
a textual IR file, destination and optimization level through the [versioned ABI](include/naxus_llvm.h).
LLVM handles stay inside this library. The caller links the object with the selected runtime.

Run `mise run build` at the repository root on macOS arm64. The library goes
to `target/backend/` for development and `lib/` in the SDK. Keep [VERSION](VERSION),
mise pins and the [Naxus wrapper](../../naxus-compiler/src/native/llvm/llvm-backend.nx) in sync.
The Rust wrapper embeds VERSION. The Naxus host bridge checks the requested version at load time.
