## llvm

Emit LLVM for typed values, control flow and receiver methods, including resource cleanup. The transfer instruction clears the local owner slot. `dropObject` releases initialized file fields before freeing the object.

- [Entry result](emitter.nx), [Slots and function bodies](body-emitter.nx), [Service functions](application-emitter.nx), [C ABI](foreign-emitter.nx), [Worker callbacks](worker-emitter.nx), [Instructions](instruction-emitter.nx), [LLVM types](llvm-format.nx), [Native calls](call-emitter.nx), [Cleanup](cleanup-emitter.nx), [Declarations](runtime-declarations.nx), [Owned record copies](record-emitter.nx), [JSON list decoding](json-decoder.nx), [String bytes](literals.nx), [Typed input](../../ir/checked-value.nx)
- [Entry and DI](../../../../scripts/bootstrap/test-codegen.py), [Collections and recursion](../../../../scripts/bootstrap/test-values.py), [Native reads and exceptions](../../../../scripts/bootstrap/test-effects.py), [SourceGraph and allocation failures](../../../../scripts/bootstrap/test-records.py)
- [ADR 0084](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0084-compiler-bootstrap.md), [ADR 0032](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0032-lexical-ownership-and-cleanup.md)
