## Method bodies

[BodyAnalysis](body/body-analysis.nx) creates the same per-receiver session
for entry code and ordinary methods. [BodyTarget](body/body-target.nx)
describes the entry sequence or method set. Nodes, syntax and members
belong to the caller and are borrowed during evaluation. Each session
owns its mutable bindings, evaluation frames and method state.

[MemberTable](body/member-table.nx) indexes declarations once per checking
session. It borrows the current member list for each query so inferred return
types remain visible. Owner chains retain declaration order. Large injected
receivers also get a name index. [JobExpansion](body/job-expansion.nx) checks
and remaps projections, finite stream forwarding and bounded job groups.
[LoopReads](body/loop-reads.nx) checks which bindings survive a loop.

[MethodInvocation](body/calls/method-invocation.nx) records the chosen
signature before emitting a call. [BodyAnalysis](body/body-analysis.nx)
translates the scoped receiver key and declaration into a graph-local
[ResolvedCall](../source/resolved-call.nx). [ApplicationLimits](effects/application-limits.nx)
uses those edges for propagation. [ReferenceQuery](../analysis/reference-query.nx)
keeps unresolved candidates separate from selected calls. Run
`python3 -B compiler/scripts/bootstrap/test-reference-structure.py` and
`python3 -B compiler/scripts/bootstrap/test-resolved-calls.py "$DEST"` from
the repository root with a self-built SDK.

For each import route, [MemberLocation](../source/member-location.nx) links
the declaration node to its name range in the verified public section.
Run `python3 -B compiler/scripts/bootstrap/test-overload-navigation.py "$DEST"`
to compare editor and LSP results for resolved calls and unfinished arguments
across source files, regenerated interfaces and Native re-exports.

When several uses in App.run violate the effective limits, ApplicationLimits
selects the earliest source token and reports the route of that same reference.
Run `python3 -B compiler/scripts/bootstrap/test-availability-diagnostics.py "$DEST"`
to compare CLI diagnostics with the editor and unsaved LSP documents.

[ModuleCheck](../driver/module-check.nx) completes missing public receivers
in a separate instruction stream. ApplicationLimits propagates selected calls
before [PublicDefinition](../source/public-definition.nx) records the inferred
and effective bounds per export and declaration. [TypeGuarantees](effects/type-guarantees.nx)
checks the entire declared or inherited set against constructor dependencies
and every public member before verification or output. The writer and verifier
consume the same checked items. From the repository root, run

```sh
python3 -B compiler/scripts/bootstrap/test-public-condition-structure.py
python3 -B compiler/scripts/bootstrap/test-public-guarantees.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-public-conditions.py "$DEST"
python3 -B compiler/scripts/bootstrap/test-public-condition-probe.py "$DEST"
```

The probe builds a temporary compiler to compare the items before rendering
and to verify that a one-sided change is detected.

[MethodContract](body/method-contract.nx) resolves the declaration, binds
parameters and checks or infers the return type. [BindingPattern](body/binding-pattern.nx)
validates destructuring, [MatchArms](body/match-arms.nx) checks coverage, and
[AtomicCall](body/atomic-call.nx) checks atomic operations and memory orders.
They share the argument reader in [BodySyntax](body/body-syntax.nx) where needed.

[MethodBody](body/method-body.nx) owns declaration order and terminal control
flow. It asks [BodyEvaluator](body/evaluation/body-evaluator.nx) to check a
block, evaluate a return value and validate the transfer. A terminal match
continues with the last arm in the same driver loop.
[MethodBoundary](body/method-boundary.nx) checks the signature and binds
parameters before evaluation. It publishes the inferred return type only
after the body succeeds. Later calls can depend on those types and on the
assigned value indices, so declarations still run in order.
[FieldAccess](body/values/field-access.nx) resolves fields and enforces
visibility. It asks the caller to evaluate a receiver only when necessary.
[BodySyntax](body/body-syntax.nx) borrows the node list
to read tokens, decode types and preserve the first diagnostic. [BodyOperators](body/body-operators.nx)
selects a checked operation after both operands are available. The caller
checks the special null comparison before evaluating the second operand.
[LocalScope](body/local-scope.nx) owns the active bindings and the generic
visibility boundary. Worker and observer callbacks save the active prefix
before reusing its slots. [ObjectFields](body/object-fields.nx) checks fields
and injection during declaration processing.

### Native layout

[RecordStorage](layout/record-storage.nx) binds checked member types to the
[storage codes](../ir/value-storage.nx) in declaration order. A list field
stores a pointer. Its element type controls the operations on the backing
store. A zero-length array retains its element alignment. A struct containing
only zero-length arrays gets a trailing byte to keep its stride positive.

[ValueLayout](layout/value-layout.nx) places fields in a fresh
[table](layout/layout-table.nx) per declaration set and target ABI. Nested
rows include their tail padding. The native SDK targets its host and takes
pointer size and alignment from the compiler built for that host. Inspection
prints the completed rows or a diagnostic with the failing field path.
[LLVM](../codegen/llvm/llvm-format.nx) maps the same codes to physical
types. Its layout intrinsics still use GEPs over those types.

Run `python3 -B scripts/bootstrap/test-layout-structure.py` and
`python3 -B scripts/bootstrap/test-layout-abi.py "$NAXUS_SDK"` from
`compiler/`. The latter checks native execution and compares a second,
32-bit set of ABI inputs against LLVM's i386 layout without a target runtime.

### Record metadata and namespace constants

[RecordMetadata](body/record-metadata.nx) reads concrete struct declarations
before method evaluation. Field positions follow the source even when the
ordinary row omits optional fields. [RecordFields](body/calls/record-fields.nx)
checks the receiver and type argument, emits metadata lookups and selects
the matching conversion expression. During a mapping, the expression stack
holds the current member. The evaluator uses the ordinary aggregate store
and list cleanup paths. A nullable mapped row has an internal value slot
and a null flag for each nullable member. The value slot alone never
determines whether a value is missing.

[NamespaceConstants](constants/namespace-constants.nx) checks the imported
constructor and its generic spread against declarations in the defining
files. [ConstantFields](constants/constant-fields.nx) infers the source row
from descriptor return types and validates the mapped scalar initializers.
[ConstantAccess](body/values/constant-access.nx) resolves qualified paths
and lexical aliases. Only a checked scalar becomes a literal. The existing
[projection fold](application/projection.nx) uses the same declarations.
Run [the native SDK checks](../../scripts/bootstrap/test-record-fields.py)
with the SDK directory as the argument.

### Evaluating a method

[BodyEvaluator](body/evaluation/body-evaluator.nx) drives the expression
and statement loops for one receiver. [MethodState](body/evaluation/method-state.nx)
keeps the active declaration, async permission, result type and return
contract together. The expression stack advances until it needs a call
or receiver. The driver saves the site and receiver before dispatching
a nested expression. The statement plan tracks unsafe depth and statement
boundaries, and resumes after each checked child. The caller supplies
the checked value stream.

A rule can return an [EvaluationStep](body/evaluation/evaluation-step.nx).
Its [action](body/evaluation/evaluation-action.nx) identifies the requested
child. On completion the index holds the checked result, with -1 indicating
failure. Zero is valid both as a node and as a result. Each receiver reuses
[request builders](body/evaluation/evaluation-request.nx). Only the evaluator's
builder sets a worker input or an anonymous aggregate type. Dispatch these
two actions immediately. The child copies the payload into its own frame
before any nested call. Suspended operations retain their own operands and
never consult the builder on resumption. The expression
stack and named calls use -2 locally to suspend an operand. Resolve that
signal inside the corresponding loop.

- The [expression stack](body/evaluation/expression-stack.nx) keeps the
  pending node and checked left operand for binary operators, shifts,
  indexing, negation and chained receivers. Nested arguments save their
  starting depth and rewind to it on failure.
- The [block walk](body/statements/block-walk.nx) pushes statements in
  reverse order, then visits them in source order. An explicit continuation
  closes each branch, runs a loop increment, restores bindings or leaves an
  unsafe scope. Snapshots for terminating paths share a buffer. Restoring a
  nested branch releases only its range.

[StatementPlan](body/statements/statement-plan.nx) and
[SpecialReceiver](body/calls/special-receiver.nx) can serve successive calls.
The step carries the enum variant across a nested payload expression.
[LocalInitializer](body/values/local-initializer.nx) keeps the name, declaration
location and binding for the lifetime of one initializer.

[OperandFlow](body/evaluation/operand-flow.nx) drives storage, scalar calls,
map entries and task operands through one loop. Each nested call uses a
separate [frame](body/evaluation/operand-frame.nx). The rule chooses which
operands and type or rounding mode to preserve across child evaluation.
[FieldInitializers](body/values/field-initializers.nx)
retains the field node before resolution replaces the list entry with a
member tag. [StoragePlan](body/values/storage-plan.nx) checks the destination
before requesting the right-hand side.

Callback bodies, match arms, streams, scoped services and call arguments can
still re-enter the evaluator. Preserve the first diagnostic and source
order. [NamedLookup](body/calls/named-lookup.nx) selects the ABI and
[SpecialReceiver](body/calls/special-receiver.nx) distinguishes local slots,
enum payloads and computed receivers. [Specialization](body/calls/specialization.nx)
and [ForwardingCall](body/calls/forwarding-call.nx) restore the caller's
bindings when a nested result fails.

### Synchronous C calls

[NativeBindings](body/native-bindings.nx) resolves the names in
`@CountedBy` and `@BorrowedFrom` against the declaration. The stored positions
count from the end, matching the argument chain. Both ordinary arguments and
the elements of `cStrings` use [ArgumentCursor](body/calls/argument-cursor.nx)
to evaluate expressions once in source order.

[ForeignCall](body/calls/foreign-call.nx) keeps the owner's local slot on
borrowed results. [ForeignLoans](body/calls/foreign-loans.nx) checks null
guards, later uses and calls nested inside the same argument list. The
[block walk](body/statements/block-walk.nx) releases inner handles in reverse
order on scope exit. The LLVM frame also covers early exits and failures.

### Worker boundaries

General evaluation steps borrow the current receiver's bindings and IR
indices. Keep these steps on the compiler thread. The tasks described by
[AwaitPlan](body/concurrency/await-plan.nx) belong to the compiled program.

[MethodPlanner](body/evaluation/method-planner.nx) considers ordinary class
and object methods ending in a return. A straight sequence of unannotated
local initializers and a return can be planned together. With a more complex
prefix only the last expression is considered. A batch needs 64 candidates
of at least 16 nodes each and 16,384 candidate nodes in total.

1. [MethodEncoder](body/evaluation/method-encoder.nx) assigns each [method](body/evaluation/method-job.nx) an
   instruction range. Its [symbol table](body/evaluation/method-symbols.nx)
   identifies spellings. The lexer accepts nonzero ASCII identifier characters,
   so up to nine characters fit exactly in 63 bits as base-128 digits.
   Longer identifiers receive negative keys after comparing their full
   spelling. Each declaration adds a spelling key and a relative
   slot to the method's part of an integer list after its initializer.
   Each distinct load records the range visible at first use. Reuse is safe
   because a planned body has one scope and duplicate declarations fall
   back to the ordinary evaluator.
2. [MethodBatch](body/evaluation/method-batch.nx) runs inline at limit one.
   A fixed pool first verifies each method's frozen instruction range.
   The worker owns the postfix stack depth, checks binding boundaries,
   records the last potentially failing instruction and accepts a
   comparison only at the end. Invalid results are filtered in declaration
   order after the join. The next pass resolves [distinct loads](body/evaluation/method-load.nx)
   against frozen declaration pairs, with a single writer per record.
   Arithmetic operands come directly from the AST. Both children share
   the current output base, which advances past each sequence node
   without allocating an output slot or an extra operand record.
3. [SignatureIndex](body/signature-index.nx) finds each plan by file and
   method. The caller checks the signature and active scope before
   [MethodProgram](body/evaluation/method-program.nx) appends checked
   values in order. A negative load target selects a parameter. Other
   targets are relative to the first output slot of the body. Unresolved
   loads produce a diagnostic at first use, preserving precedence for
   earlier errors such as an invalid shift.
   The encoder marks potentially failing operations, including computed
   shift counts and radix literals that could overflow. An unresolved load
   extends this range to the entire body to preserve diagnostic order.
   [MethodBuffer](body/evaluation/method-buffer.nx) stages just this
   prefix. On success it resolves parameter slots and rebases relative
   operands, then the remaining instructions expand directly into the
   output. On error no buffered value is published. Methods without a
   risky prefix skip allocation. String-bearing values stay on the caller
   thread.
4. [LinearReturn](body/evaluation/linear-return.nx) checks active slots for
   the return-only path after the general evaluator processes the prefix.
   Unsupported shapes, non-integer slots and unconfirmed result types keep
   the general evaluator. An inferred result is published only after success.

The timing counters report structural plans before signature and scope
validation. The body count is a subset of linear plans. `operand steps`
counts distinct load records and arithmetic relocations following a
sequence. `load records` isolates the allocated records, which can include
candidates that later fall back. A return-only plan needs no load records.
Final checked values, diagnostics and LLVM IR retain declaration order.

| Directory | Responsibilities |
| --- | --- |
| [evaluation](body/evaluation) | Evaluation session, pending expression frames and integer method plans and ordered publication |
| [statements](body/statements) | Statement order, pending branches and loops, and restoration of local scope |
| [values](body/values) | [Aggregate fields and moves](body/values/aggregate-init.nx), [collections](body/values/collection-access.nx), [field reads](body/values/field-access.nx), [writable addresses](body/values/storage-address.nx), [bindings](body/values/local-binding.nx), [regions](body/values/region-scope.nx) and [error layouts](body/values/error-layout.nx) |
| [calls](body/calls) | [Overload resolution and dispatch](body/calls/method-invocation.nx), [generic substitutions](body/calls/generic-call.nx), [callbacks](body/calls/callback-binding.nx), [C ABI](body/calls/foreign-call.nx), [strings](body/calls/text-call.nx), [decimals](body/calls/decimal-call.nx), [JSON](body/calls/json-call.nx) and [Kv](body/calls/kv-call.nx) |
| [concurrency](body/concurrency) | [Task calls](body/concurrency/task-call.nx), [map loops](body/concurrency/task-group.nx), [thread operations](body/concurrency/thread-call.nx) and [worker scopes](body/concurrency/worker-frame.nx) |

Three rules depend on when evaluation takes place.

- [ArgumentCursor](body/calls/argument-cursor.nx) visits method, native
  and C arguments in source order. Each call owns its cursor. Its remaining
  count after each argument selects the corresponding reversed C parameter.
  [NamedInvocation](body/calls/named-invocation.nx) resumes the selected
  protocol after each child. The C string vector retains its linked order.
- [TaskLoop](body/concurrency/task-loop.nx) drives await, mapping and stream
  requests. [WorkerFrame](body/concurrency/worker-frame.nx) requests the
  worker block before the optional return value and restores shadowed
  locals on both success and failure.
- [ResourceBindings](body/resource-bindings.nx) resolves the resource and
  its release function in the declaring FFI file. The object owns a field
  initialized by a factory. A synchronous call borrows that field.
- [NativeSignature](body/calls/native-signature.nx) separates resources,
  values and effects. Check the declaration before evaluating native arguments.
  [FileCall](body/calls/file-call.nx) validates the handle before the line flag.
  [GuardClause](body/calls/guard-clause.nx) and
  [FactoryProjection](body/calls/factory-projection.nx) check the shape of
  specialized calls. A projection still evaluates every argument once.
- [Assignment](body/values/assignment.nx) rejects read-only targets before
  evaluating the right-hand side. A call may grow the list, so recreate its
  address from the saved base and index immediately before the store.
  [ArenaCollection](body/values/arena-collection.nx) checks row fields using
  the owner's member chain before the evaluator visits the capacity.
- [ObserverCall](body/concurrency/observer-call.nx) checks the operation and
  its arguments. [ObserverFrame](body/concurrency/observer-frame.nx) hides
  outer bindings and restores them even if the callback fails. Service and
  thread blocks share the scope lifetime in [CallbackScope](body/concurrency/callback-scope.nx).
  [ScopedService](body/calls/scoped-service.nx) checks the service owner.
  [SharedLocal](body/concurrency/shared-local.nx) keeps atomic slots directly
  addressable.

[ObjectMethods](body/object-methods.nx) resolves repeated dependency indices
once per receiver in reverse declaration order. [Layouts](body/layouts.nx)
reuses validated enum variants via the check's [SignatureIndex](body/signature-index.nx).
Each importing file still controls which names are visible.

## di

Before evaluating the entry, [DependencyPolicy](di/dependency-policy.nx)
checks constructor edges against direct `allowDependencies` calls in
`compose(ClassRef)`. Diagnostics identify the dependency path and the
decorator that restricts it. For a literal entry result,
[ObjectMethods.checkInjected](body/object-methods.nx) checks the methods
of directly injected classes even when the entry makes no calls. Its
temporary instructions stay separate from the entry result.

For Native synchronous calls, [ScopeDependencies](di/scope-dependencies.nx)
registers the target of a constructor parameter imported from
[`@naxus/di/factory`](../../packages/@naxus/di/factory.nx).
Every `create()` starts a new child. Its constructor can use the producing
service's scope and the application scope. When a method forwards the fresh
child, [MethodBoundary](body/method-boundary.nx) adds a borrowed storage
parameter after overload selection. The caller keeps that storage alive for
the entire expression, including subsequent receiver calls. On completion
[BodyEvaluator](body/evaluation/body-evaluator.nx) ends the children in
reverse creation order, detaching subscriptions before freeing owned objects.

Run `python3 -B compiler/scripts/bootstrap/test-expression-scope.py "$DEST"`
from the repository root with a self-built SDK. The
[fixture](../../scripts/bootstrap/fixtures/expression-scope/reader.nx)
uses ordinary methods and a transaction-local counter. It checks the lifetime
of the session and the returned rows without opening a database connection.

Resolve constructor-injected methods and match the entry interceptor to an error overload.
For HTTP and database entries, [Application](application/application.nx) resolves providers and routes in declaration order.
[ServiceBody](application/service-body.nx) checks handlers and delegates receiver and overload selection to [ServiceCalls](application/service-calls.nx). [Queries](application/queries.nx) resolves SQL projections.
[ServiceIr](application/service-ir.nx) records their types, arguments and schemas for code generation.

[RequestCalls](application/request-calls.nx) selects ordinary services with scalar signatures and records arguments in source order. [RequestMethods](application/request-methods.nx) checks each service with ObjectMethods and uses the ordinary C argument and conversion checks for direct calls. The application root separates the request instructions from a single method section with its own operand indices. Both sections remain visible to effect checking and library selection.

- [Application declarations](application/declarations.nx), [Schema projections](application/projection.nx), [Entry and injected calls](checker.nx), [Method signatures](body/object-methods.nx), [Call diagnostics](body/call-diagnostics.nx), [Constructor scope checks](di/scope-dependencies.nx), [Error overloads](di/handlers.nx), [Typed instructions](../ir/checked-value.nx)
- [Injected methods](../../scripts/bootstrap/test-codegen.py), [Recursive error dispatch](../../scripts/bootstrap/test-effects.py), [SourceGraph and allocation failures](../../scripts/bootstrap/test-records.py)
- [ADR 0001](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0001-compile-time-di.md), [ADR 0036](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0036-interceptor-scopes.md)

## values

Validate declarations, initializer fields, collection element types, index bounds and block-local variables.

- [Array constant indices](types/array-bounds.nx), [Binary operators](../ir/binary-op.nx), [Declaration order](body/layouts.nx), [Type arguments and expression checks](body/evaluation/body-evaluator.nx), [Source positions](../diagnostic/diagnostics.nx)
- [Token and node iteration](../../scripts/bootstrap/test-values.py), [Differential survey](../../scripts/compatibility/test-compat.py)
- [ADR 0043](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0043-collection-value-copy.md)

## ownership

For suites, [FieldVisibility](body/field-visibility.nx) resolves fields
of injected receivers against their original declarations.
[LocalScope](body/local-scope.nx) follows stored references to the borrowed
slot and checks later reads, including reads on loop back edges.
[ObserverCall](body/concurrency/observer-call.nx) checks whether a receiver
can publish through its declared type. Run
`python3 -B compiler/scripts/bootstrap/test-generation.py "$DEST"` to
check the [saved files and overlays](../../scripts/bootstrap/semantic_diagnostics.py)
with generator tracing enabled.

Check private fields, receiver borrows, moved locals and native handle initialization. For returned objects, follow `ObjectMethods.read`, `MemberTable.transferable` and `CleanupEmitter.dropObject`.

- [Object fields and method declarations](body/object-methods.nx), [Move and borrow checks](body/method-body.nx), [Local slots](body/local.nx), [Native signatures](body/native-bindings.nx)
- [Move and unwind](../../scripts/bootstrap/test-values.py), [Returned handle fixture](../../scripts/bootstrap/fixtures/returned/main.nx), [Handles and descriptor counts](../../scripts/bootstrap/test-effects.py)
- [ADR 0033](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0033-runtime-object.md), [ADR 0055](https://github.com/naxus-lang/naxus-docs/blob/main/adr/compiler/0055-file-io-and-native-ownership.md)

## Completed method lookup

The `finish` instruction points to the method header through its left operand. When looking for a layout or a published method, the checker walks backwards and skips each completed body. Layout declarations occur outside those bodies. Look up overloads by the full method name, including the parameter suffix.

## Integer literals

[IntegerLiteral](types/integer-literal.nx) reads the magnitude in the token's
radix and keeps the sign separate until it can produce canonical decimal text.
Constants, array lengths and template operands with a known type use the same
reader and range check. Array storage limits are checked separately.

[IntegerConstraints](types/integer-constraints.nx) groups unresolved operands
by checked instruction index. A local, its loads and same-type operations share
a group. A type annotation or a parameter of the selected overload settles the
group. A fixed operand cannot be retagged. At the end of each method, remaining
groups use the current default `int` (`i32`). Use `i64` for signed 64-bit
intermediates, including the operands of a wide product. A checked integer immediate has
`left == -3`, its type in `typeName` and its decimal value in `op`.
Backends use this value directly and apply width and signedness to operations.

Run these checks from the repository root with a self-built SDK. The Native
tests use that SDK. The script builds a private comparison SDK for the JS
fixtures unless you pass an existing one as its second argument.

```sh
python3 -B compiler/scripts/bootstrap/test-integer-structure.py
python3 -B compiler/scripts/bootstrap/test-integer-literals.py "$DEST"
```
