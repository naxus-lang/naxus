## bootstrap

Build a new compiler or app using the SDK under its explicit root. Keep object generation and link input selection in the Naxus driver.

On macOS, the host passes `-dead_strip` to the linker at optimization levels 2 and 3. This removes unused symbols within the selected runtime inputs, including individual members of the prebuilt core archive. Debug keeps its normal link settings.

- [CLI](../main.nx), [Build](native-build.nx), [LLVM](llvm/llvm-backend.nx), [SDK](sdk/sdk-resolver.nx), [Link inputs](linker/clang-linker.nx), [Host ABI](bootstrap-ffi.nx), [LLVM loader and clang invocation](../../../runtime/naxus_bootstrap.c)
- [Generation and artifact comparison](../../../scripts/bootstrap/test-stages.py), [Runtime selection](../../../scripts/architecture/test-runtime.py), [Isolated application tests](../../../scripts/bootstrap/test-applications.py)
- [ADR 0084](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0084-compiler-bootstrap.md), [ADR 0079](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0079-sdk-llvm.md)
