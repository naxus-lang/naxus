## llvm

Emit LLVM for typed values, control flow and receiver methods, including resource cleanup. The transfer instruction clears the local owner slot. `dropObject` releases initialized file fields before freeing the object.

[ForeignEmitter](foreign-emitter.nx) checks C integer ranges, array counts,
required pointers and UTF-8 before handing values to the caller. It passes
the failure code through the existing method cleanup path. Handle cleanup
clears its slot so a later frame exit can safely visit it again. Merge
external declarations with the runtime header after collecting both sets,
since a library function such as `strlen` can occur in both.

Run `python3 -B scripts/bootstrap/test-c-abi.py "$NAXUS_SDK"` in `compiler/`
for the synchronous C fixtures, including ASan and allocation failures.

Numeric emission formats extra SSA names only for operations that use them.
For synchronous numeric worker loops, the context holds the jobs and the
borrowed input list until the pool joins. Only the current job is writable.

For scoped threads, the checked worker header counts the captures immediately
following it. Each spawn has a separate stack frame with one LP64 word per
input. The caller stores a typed scalar directly in its word or a pointer for
a shared input. Workers read scalars from the frame. Scope exit joins every
started worker before releasing the caller's storage, including on failure.
Run `python3 -B scripts/bootstrap/worker_capture.py "$NAXUS_SDK"` in `compiler/`
to check synchronized reads, rejection cases and cleanup in both profiles.

String assignment and replacement of an owned temporary use one internal `nx.text.replace` function. It consumes the supplied value, frees the prior owner and updates the slot. Acquire a copy before replacing a local that may alias its source. Keep error branches in the caller so each operation retains its existing failure behavior. The helper and the record drop functions stay out of line. This prevents LLVM from promoting thousands of independent owners into values that have to be merged on the way to a common error exit.

The [method recovery emitter](recovery-emitter.nx) dispatches errors after local cleanup. It borrows the selected payload, clears the failure slot before calling the handler, and releases owned I/O fields after the call. The [application test](../../../scripts/bootstrap/method_recovery.py) covers local and imported error layouts, I/O failures and a successful call after recovery.

The first eight owned string temporaries in each function use individual slots. Additional temporaries share a zero-initialized stack array. Both return and error paths release the occupied slots through a single loop. This limits the number of independent values that LLVM must track across branches. The [temporaries fixture](../../../scripts/bootstrap/fixtures/temporaries/main.nx) exercises repeated assignment and early exits.

The instruction dispatcher handles operands without generated code, loads and common calls before entering the larger lowering function. Decimal instruction names use pairs of digits, including zero padding in trailing pairs. The [code generation tests](../../../scripts/bootstrap/test-codegen.py) check all pairs and boundaries between digit lengths.

[BodyPreparation](body-preparation.nx) folds eligible operations before
layout discovery. [WorkerBody](worker-body.nx) emits thread functions and
[LocalEvents](local-events.nx) emits local dispatch helpers.
[ModuleWriter](module-writer.nx) assembles method fragments in source order.
The IR written by `compile` precedes LLVM optimization. For native builds,
[NativeBuild](../../native/native-build.nx) sends this IR to the
[LLVM backend](../../../backend/llvm/src/llvm.c), which verifies the
module and runs the selected LLVM pass pipeline before emitting the object.
Release projects default to `default<O2>` unless the build configuration
overrides the optimization level.

[FramePlan](frame-plan.nx) keeps entry and method cleanup separate. [SlotEmitter](slot-emitter.nx)
reserves storage, [FunctionEmitter](function-emitter.nx) assembles functions,
and [CatchHandlers](catch-handlers.nx) collects dispatch labels with their bodies.
[ModuleHeader](module-header.nx) selects declarations and entry signatures.
[NumericEmitter](numeric-emitter.nx) handles numeric instructions and atomics.
[RuntimeCalls](runtime-calls.nx) lowers calls to the runtime.

[ArrayStorage](array-storage.nx) follows inline array fields through plain
records and enum payloads. Local methods write these results into caller
storage. Imported calls and public forwarders keep their original signatures.
Constructors and projections use typed field addresses and bulk transfers.
LLVM computes the extent from the storage type, including padding. A fresh
array can become a local directly. A binding copied from another local or a
read-only parameter needs its own storage. The [array result tests](../../../scripts/bootstrap/test-array-results.py)
check independent values, read failures and native code growth on macOS.

For unsplit modules above 512 values, [Literals](literals.nx) can reuse an earlier
immutable global. The cache is local to this module. It compares the entire
spelling on every hit, so a collision only costs an extra definition.
In an eligible unsplit body of at most 256 values, [LiteralQueries](literal-queries.nx)
can replace a loop lookup on a nonempty fixed string of up to 64 Unicode scalars.
An escaped or reassigned slot disables the lookup. Clamp the index before
loading from the table and return -1 for both negative and past-end indices.

During layout discovery, body preparation collects the string, file and native handle fields that need cleanup. Both normal and exceptional exits use the destructor selected by semantic analysis. The null check skips uninitialized fields. Run `python3 -B scripts/bootstrap/test-native-handles.py "$NAXUS_SDK" --libpq` in `compiler/` for the ownership and offline libpq tests.

- [Entry result](emitter.nx), [Slots and function bodies](body-emitter.nx), [Service functions](application-emitter.nx), [Request calls](request-emitter.nx), [C ABI](foreign-emitter.nx), [Worker callbacks](worker-emitter.nx), [Instructions](instruction-emitter.nx), [LLVM types](llvm-format.nx), [Native calls](call-emitter.nx), [Cleanup](cleanup-emitter.nx), [Declarations](runtime-declarations.nx), [Owned record copies](record-emitter.nx), [JSON list decoding](json-decoder.nx), [String bytes](literals.nx), [Typed input](../../ir/checked-value.nx)
- [Entry and DI](../../../scripts/bootstrap/test-codegen.py), [Collections and recursion](../../../scripts/bootstrap/test-values.py), [Native reads and exceptions](../../../scripts/bootstrap/test-effects.py), [SourceGraph and allocation failures](../../../scripts/bootstrap/test-records.py)
- [ADR 0084](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0084-compiler-bootstrap.md), [ADR 0032](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0032-lexical-ownership-and-cleanup.md)

### Ordered method output

[BodyEmitter](body-emitter.nx) assigns operands and storage in stream order.
[FunctionEmitter](function-emitter.nx) owns cleanup and return paths.
[MethodInstructions](method-instructions.nx) walks one method between its
header and finish. It reads assigned operands, skips operand-only values
and reports early returns to the caller. [InstructionEmitter](instruction-emitter.nx)
lowers individual operations and delegates branches, labels and loop control
to [ControlEmitter](control-emitter.nx). Only the resulting text fragments
can be handed to the existing workers. The traversal still uses the
compiler's shared lists. [MethodOutput](method-output.nx) records the slots of methods
that have private bodies. It sends the destination, opcode and two operands
of common integer instructions as separate fragments. Other instructions use
the standard lowering and supply complete text. A following alias must still
see the original body synchronously. Split modules keep their own writer.

The [TextBatch implementation](../../../runtime/naxus_batch.c) copies the bytes
before returning to Naxus. It knows only pairs of strings, a separator and a
terminator. Pooled strings and compiler data never cross a thread boundary.
Each worker formats a disjoint set of groups. The caller owns the first set
and any set whose thread fails to start. With one worker it does all the work.
The caller joins the workers, copies their results in header order, then frees
the group storage. If the batch cannot open, the caller uses the original writer.
A failed batch cannot publish a partial module.
