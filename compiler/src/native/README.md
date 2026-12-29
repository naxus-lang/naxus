## bootstrap

Build a new compiler or app using the SDK under its explicit root. Keep object generation and link input selection in the Naxus driver.

On macOS, the host passes `-dead_strip` to the linker at optimization levels 2 and 3. This removes unused symbols within the selected runtime inputs, including individual members of the prebuilt core archive. Debug keeps its normal link settings.

The development SDK builds core, host, SHA-256 and task archives with the suffix `_debug.a` at -O0 and `.a` at -O2. The host archive keeps I/O, process, path and file type operations in separate members. The remaining bootstrap calls select a temporary object outside the archive, so a change to that object does not invalidate an application that only uses standard APIs. Binary operations and UTF-8 processing occupy separate host members. Neither pulls in the compiler bridge or an encoding provider. Each task archive contains separate members for task groups, stack switching, reactive sources and observers. The driver selects the archive only for task or reactive operations. Missing archives and optimization levels 1 and 3 use C and assembly inputs. The [driver tests](../../scripts/bootstrap/test-driver.py) inspect link arguments and execute both profiles.

For ordinary native methods, the [reachability pass](linker/native-reachability.nx) runs after semantic checks. The driver matches live C calls to the declaration paths in the module's `[target.native.links]` table. The [SDK input selector](sdk/sdk-inputs.nx) maps those requirements to archives, sources and flags. The linker passes the completed plan to the SDK host. The [native link tests](../../scripts/bootstrap/test-native-links.py) cover selection, cache behavior and failed rebuilds.

[NativeSelection](linker/native-selection.nx) consumes the emitted checked stream once for each module or application. Module roots are its exports. Application roots are the entry or request calls. A library declaration, an unreachable method and the separate verification stream do not request a package. Module receipts retain direct uses by qualified name. The application follows recorded links, deduplicates by implementation identity and passes one [NativePlan](linker/native-plan.nx) to executable reuse and linking. Desktop UI output selects the desktop ABI directly.

Run [test-native-plan.py](../../scripts/bootstrap/test-native-plan.py) with an SDK path and `--require-cache --require-desktop` on the default macOS toolchain with a workspace SDK. For a preview SDK without Desktop, omit `--require-desktop` to verify missing input diagnostics. [test-native-plan-probe.py](../../scripts/bootstrap/test-native-plan-probe.py) builds an isolated compiler to count extraction and check that a change in declaration encoding does not reach the linker.

- [CLI](../main.nx), [Build](native-build.nx), [LLVM](llvm/llvm-backend.nx), [SDK](sdk/sdk-resolver.nx), [Linker](linker/clang-linker.nx), [Host ABI](bootstrap-ffi.nx), [LLVM loader and clang invocation](../../runtime/naxus_bootstrap.c)
- [Generation and artifact comparison](../../scripts/bootstrap/test-stages.py), [Runtime selection](../../scripts/architecture/test-runtime.py), [Isolated application tests](../../scripts/bootstrap/test-applications.py)
- [ADR 0084](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0084-compiler-bootstrap.md), [ADR 0079](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0079-sdk-llvm.md)

## Text conversion

After reachability, [ScalarChoices](../ir/scalar-choices.nx) follows checked arguments, returns and local stores. [TextCodecs](../ir/text-codecs.nx) shares each call’s possible encodings between LLVM and Native selection. Unknowns keep every candidate. A fixed UTF-8 call needs no provider. For the other encodings LLVM supplies a callback according to the actual tag.

Each SDK record (`naxus_utf16le.txt`, `naxus_utf16be.txt`, `naxus_cp932.txt`) names the source or object implementing the [byte contract](../../runtime/naxus_text.h) and any required libraries. A replacement can supply the same symbol without requesting iconv. The [I/O checks](../../scripts/bootstrap/io_codecs.py) exercise both archive and source layouts, including a test object that fails conversion.
