function scalarCount(text, end = text.length) {
  if (end < 0) return -1n;
  let count = 0;
  for (let i = 0; i < end; count++) i += text.codePointAt(i) > 0xffff ? 2 : 1;
  return BigInt(count);
}
