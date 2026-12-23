// Convert only exact boundaries, including the one just past the last scalar.
function utf8Boundary(text, target, fromBytes) {
  if (target < 0n || target > text.length * 3) return -1n;
  const goal = Number(target);
  let bytes = 0, scalars = 0;
  for (const ch of text) {
    if ((fromBytes ? bytes : scalars) >= goal) break;
    const c = ch.codePointAt(0);
    bytes += c < 128 ? 1 : c < 2048 ? 2 : c < 65536 ? 3 : 4;
    scalars++;
  }
  if ((fromBytes ? bytes : scalars) !== goal) return -1n;
  return BigInt(fromBytes ? scalars : bytes);
}
