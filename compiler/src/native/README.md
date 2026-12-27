## bootstrap

Build a new compiler or app using the SDK under its explicit root. Keep object generation and link input selection in the Naxus driver.

On macOS, the host passes `-dead_strip` to the linker at optimization levels 2 and 3. This removes unused symbols within the selected runtime inputs, including individual members of the prebuilt core archive. Debug keeps its normal link settings.

The development SDK builds core, host and task archives with the suffix `_debug.a` at -O0 and `.a` at -O2. The host archive keeps I/O, process, path and bootstrap operations in separate members. Only request it when one of these units is needed. An I/O program still needs `-liconv` and does not pull in the compiler bridge. Each task archive contains separate members for task groups, stack switching, reactive sources and observers. The driver selects the archive only for task or reactive operations. Missing archives and optimization levels 1 and 3 use C and assembly inputs. The [driver tests](../../scripts/bootstrap/test-driver.py) inspect link arguments and execute both profiles.

For ordinary native methods, the [reachability pass](linker/native-reachability.nx) runs after semantic checks. The driver matches live C calls to the declaration paths in the module's `[target.native.links]` table. The linker emits one request per library through the existing SDK host. The [native link tests](../../scripts/bootstrap/test-native-links.py) cover selection, cache behavior and failed rebuilds.

- [CLI](../main.nx), [Build](native-build.nx), [LLVM](llvm/llvm-backend.nx), [SDK](sdk/sdk-resolver.nx), [Link inputs](linker/clang-linker.nx), [Host ABI](bootstrap-ffi.nx), [LLVM loader and clang invocation](../../runtime/naxus_bootstrap.c)
- [Generation and artifact comparison](../../scripts/bootstrap/test-stages.py), [Runtime selection](../../scripts/architecture/test-runtime.py), [Isolated application tests](../../scripts/bootstrap/test-applications.py)
- [ADR 0084](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0084-compiler-bootstrap.md), [ADR 0079](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0079-sdk-llvm.md)
