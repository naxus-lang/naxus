## di

Resolve constructor-injected methods and match the entry interceptor to an error overload.
For HTTP and database entries, [Application](application/application.nx) resolves providers and routes in declaration order.
[ServiceBody](application/service-body.nx) checks calls and handlers. [Queries](application/queries.nx) resolves SQL projections.
[ServiceIr](application/service-ir.nx) records their types, arguments and schemas for code generation.

- [Application declarations](application/declarations.nx), [Schema projections](application/projection.nx), [Entry and injected calls](checker.nx), [Method signatures](body/object-methods.nx), [Call diagnostics](body/call-diagnostics.nx), [Constructor scope checks](di/scope-dependencies.nx), [Error overloads](di/handlers.nx), [Typed instructions](../ir/checked-value.nx)
- [Injected methods](../../../scripts/bootstrap/test-codegen.py), [Recursive error dispatch](../../../scripts/bootstrap/test-effects.py), [SourceGraph and allocation failures](../../../scripts/bootstrap/test-records.py)
- [ADR 0001](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0001-compile-time-di.md), [ADR 0036](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0036-interceptor-scopes.md)

## values

Validate declarations, initializer fields, collection element types, index bounds and block-local variables.

- [Array constant indices](types/array-bounds.nx), [Binary operators](../ir/binary-op.nx), [Declaration order](body/layouts.nx), [Type arguments and expression checks](body/method-body.nx), [Source positions](../diagnostic/diagnostics.nx)
- [Token and node iteration](../../../scripts/bootstrap/test-values.py), [Differential survey](../../../scripts/compatibility/test-compat.py)
- [ADR 0043](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0043-collection-value-copy.md)

## ownership

Check private fields, receiver borrows, moved locals and native handle initialization. For returned objects, follow `ObjectMethods.read`, `MethodBody.transferable` and `BodyEmitter.dropObject`.

- [Object fields and method declarations](body/object-methods.nx), [Move and borrow checks](body/method-body.nx), [Local slots](body/local.nx), [Native signatures](body/native-bindings.nx)
- [Move and unwind](../../../scripts/bootstrap/test-values.py), [Returned handle fixture](../../../scripts/bootstrap/fixtures/returned/main.nx), [Handles and descriptor counts](../../../scripts/bootstrap/test-effects.py)
- [ADR 0033](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0033-runtime-object.md), [ADR 0055](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0055-file-io-and-native-ownership.md)

## Completed method lookup

The `finish` instruction points to the method header through its left operand. When looking for a layout or a published method, the checker walks backwards and skips each completed body. Layout declarations occur outside those bodies. Look up overloads by the full method name, including the parameter suffix.
