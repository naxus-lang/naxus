function shift(value, count, right) {
  if (count < 0n || count >= 64n) throw new RangeError("invalid shift count");
  return right ? value >> count : BigInt.asIntN(64, value << count);
}
