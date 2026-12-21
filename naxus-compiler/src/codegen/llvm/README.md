## llvm

Emit LLVM for typed values, control flow and receiver methods, including resource cleanup. The transfer instruction clears the local owner slot. `dropObject` releases initialized file fields before freeing the object.

The first eight owned string temporaries in each function use individual slots. Additional temporaries share a zero-initialized stack array. Both return and error paths release the occupied slots through a single loop. This limits the number of independent values that LLVM must track across branches. The [temporaries fixture](../../../../scripts/bootstrap/fixtures/temporaries/main.nx) exercises repeated assignment and early exits.

During layout discovery, the body emitter collects only the string and file fields that need cleanup. Both normal and exceptional exits use this ordered subset for object destruction.

- [Entry result](emitter.nx), [Slots and function bodies](body-emitter.nx), [Service functions](application-emitter.nx), [C ABI](foreign-emitter.nx), [Worker callbacks](worker-emitter.nx), [Instructions](instruction-emitter.nx), [LLVM types](llvm-format.nx), [Native calls](call-emitter.nx), [Cleanup](cleanup-emitter.nx), [Declarations](runtime-declarations.nx), [Owned record copies](record-emitter.nx), [JSON list decoding](json-decoder.nx), [String bytes](literals.nx), [Typed input](../../ir/checked-value.nx)
- [Entry and DI](../../../../scripts/bootstrap/test-codegen.py), [Collections and recursion](../../../../scripts/bootstrap/test-values.py), [Native reads and exceptions](../../../../scripts/bootstrap/test-effects.py), [SourceGraph and allocation failures](../../../../scripts/bootstrap/test-records.py)
- [ADR 0084](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0084-compiler-bootstrap.md), [ADR 0032](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0032-lexical-ownership-and-cleanup.md)
