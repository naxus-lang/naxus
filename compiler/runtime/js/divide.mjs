function divide(a, b, remainder) {
  // BigInt rejects zero divisors. Native also traps on INT64_MIN / -1.
  if (a === -9223372036854775808n && b === -1n) {
    throw new RangeError("integer overflow");
  }
  return remainder ? a % b : a / b;
}
