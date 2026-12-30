# Decimal

A decimal crossing a call boundary is an immutable, canonical ASCII span.
It has an optional minus sign, at least one digit before the optional point,
and no redundant leading or fractional trailing zeros. Zero is always `0`.
Inputs are borrowed. A successful Native call returns an owned string with
the usual copy and drop rules. The width and alignment of a decimal field
stay those of a string reference. Scales use `int` and Native integer
conversion preserves all bits of an explicit `i64`.

## Checked operations

[DecimalPolicy](packages/@naxus/math/decimal-policy.nx) validates the spelling,
normalizes literals and names the seven rounding modes.
[DecimalRounding](packages/@naxus/math/decimal-rounding.nx) decides whether to
increment a truncated quotient. The short Native HalfUp specialization reads
the same threshold. Carry and zero trimming still take the full path.
[DecimalDigits](packages/@naxus/math/decimal-digits.nx) aligns coefficients at
the larger scale for addition or subtraction and adds scales for multiplication.
Little-endian limbs hold nine digits each. The largest intermediate product
including carry and the destination limb is below 10^18. Division brings
down one digit at a time and checks the exact remainder. After cancellation a
terminating denominator has only factors of two and five. For a d-digit
denominator both exponents are below 4d. A remainder at that bound signals
nonterminating exact division. Requested rounding uses the next digit and
whether a nonzero remainder remains.

JavaScript loads the checked SDK methods before fingerprinting and retains the
methods used by live operations. Integer conversion uses the exact integer
operand. Decimal coefficients never pass through a binary float.
An entry interceptor receives codes 1 (zero divisor), 2 (nonterminating),
3 (malformed) and 4 (negative scale). A directly negative scale is diagnosed
at the call. JSON number tokens, including exponent forms and wide integers,
continue through their independent JSON validation paths.

## Native ownership and verification

On macOS arm64 the development SDK compiles
[DecimalStorage](standard/decimal/decimal-storage.nx) into `decimal.o`.
The [ABI adapter](standard/decimal/abi.ll) preserves all existing entry
points. The checked service reads borrowed spans and uses the List byte
primitives to manage one zeroed workspace. It places two little-endian
coefficients and a product or remainder in disjoint slices. Division owns
an expandable quotient. Rounding by one uses just the input coefficient,
including one spare byte for carry. A null result without a domain code
propagates allocation failure. All workspaces are released before return.

The development archive omits the standalone C arithmetic. JSON conversions
live in a separate member so reading JSON integers pulls in no Decimal
code. Single-source builds, historical compilers and the release assembly
retain their compatible C path. They cannot depend on an archive built by
the development compiler. A separate test adapter in
[fixtures](scripts/bootstrap/fixtures/decimal) links the list-based Naxus
implementation to the identical caller. It remains available as a control
for lifetime checks.

From the repository root on macOS arm64, run the following with a freshly
built development SDK.

```sh
mise exec -- python3 -B compiler/scripts/bootstrap/test-decimal.py "$sdk" --track
```

The test checks exact text and exit codes on Native and JS in both profiles.
The tracked builds link identical caller IR against each implementation,
enable ASan and UBSan, count outstanding bytes and allocations, and inject
allocation failures in a nested expression. No test replaces an installed SDK.
