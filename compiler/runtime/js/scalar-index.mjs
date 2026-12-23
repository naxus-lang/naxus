// Naxus indexes Unicode scalars. JS string offsets count UTF-16 units.
function scalarOffset(text, index) {
  if (index < 0n || index > text.length) return -1;
  const end = Number(index);
  let offset = 0;
  for (let i = 0; i < end; i++) {
    if (offset === text.length) return -1;
    offset += text.codePointAt(offset) > 0xffff ? 2 : 1;
  }
  return offset;
}
