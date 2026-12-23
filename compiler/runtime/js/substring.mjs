function substring(text, start, end) {
  const a = scalarOffset(text, start);
  const b = scalarOffset(text, end);
  if (a < 0 || b < a) throw new RangeError("invalid substring bounds");
  return text.slice(a, b);
}
